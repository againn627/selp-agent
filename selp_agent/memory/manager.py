"""记忆管理器：统一处理写入、检索、压缩和上下文构建。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import tiktoken

from ..agent.context import build_context
from ..config import USER_DATA_DIR, COMPACT_THRESHOLD, KEEP_TOKENS
from ..logging_utils import get_logger
from .file_memory import MemoryFileStore
from .skill_store import SkillFileStore
from .store import MemoryStore

_tiktoken_enc = tiktoken.get_encoding("cl100k_base")


# 工具结果持久化阈值：超过此字符数则写入磁盘
MAX_TOOL_RESULT_CHARS = 50_000

# Skill 注入的 token 上限，超过则只注入名称
SKILL_MAX_TOKENS = 2000

# 幂等工具：同参数重复调用时只保留最后一次结果
DEDUP_TOOLS = {
    "read_file",
    "read_skill_readme",
    "list_files",
}


class AsyncCompactThread(threading.Thread):
    """后台异步压缩线程：调用 LLM 生成摘要，不阻塞主请求。"""

    def __init__(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        manager: "MemoryManager",
        llm: Any,
        on_finished: Callable[[str, bool], None] | None = None,
    ):
        super().__init__(daemon=True)
        self.session_id = session_id
        self.messages = messages
        self.manager = manager
        self.llm = llm
        self._on_finished = on_finished

    def run(self) -> None:
        success = False
        try:
            if getattr(self.manager, "_closed", False):
                return
            old_summary_row = self.manager.store.summaries.get_latest_summary(self.session_id)
            existing_summary = old_summary_row["summary_text"] if old_summary_row else ""
            summary_text = self.manager._summarize_messages(
                self.messages, llm=self.llm, existing_summary=existing_summary
            )
            source_until_message_id = self.messages[-1]["id"]
            if (
                getattr(self.manager, "_closed", False)
                or self.session_id not in self.manager._compressing_sessions
            ):
                return
            self.manager.store.summaries.replace_summary(
                session_id=self.session_id,
                summary_text=summary_text,
                open_tasks=None,
                source_until_message_id=source_until_message_id,
            )
            self.manager.logger.info(
                "异步压缩完成: session_id=%s compacted_messages=%s source_until=%s",
                self.session_id,
                len(self.messages),
                source_until_message_id,
            )
            success = True
        except Exception:
            self.manager.logger.exception("异步压缩失败")
        finally:
            if self._on_finished:
                try:
                    self._on_finished(self.session_id, success)
                except Exception:
                    self.manager.logger.exception("异步压缩回调异常")


class MemoryManager:
    def __init__(
        self,
        db_path: str | None = None,
        store: MemoryStore | None = None,
    ):
        self.store = store or MemoryStore(db_path=db_path)
        self.file_store = MemoryFileStore(max_chars=2000)
        self.skill_store = SkillFileStore()
        self.logger = get_logger("selp_agent.memory.manager")
        self.tool_registry = None
        self.current_session_id: str | None = None
        # 正在异步压缩中的 session 集合，防止并发压缩
        self._compressing_sessions: set[str] = set()
        # 保存活跃异步压缩线程的引用，防止被 GC 提前回收
        self._active_compact_threads: list[AsyncCompactThread] = []
        self._threads_lock = threading.Lock()
        # 压缩回调：供上层（SSE / UI）订阅
        self.on_compact_start: Callable[[], None] | None = None
        self.on_compact_end: Callable[[], None] | None = None
        # 关闭标记，用于阻止后台线程继续使用已关闭的数据库
        self._closed = False

    def create_session(self, title: str = "默认会话") -> str:
        return self.store.sessions.create_session(title=title)

    def record_user_message(self, session_id: str, content: str) -> int:
        return self.store.sessions.add_message(
            session_id=session_id,
            role="user",
            kind="user",
            content=content,
        )

    def record_assistant_message(
        self,
        session_id: str,
        content: str,
        llm: Any | None = None,
    ) -> int:
        return self.store.sessions.add_message(
            session_id=session_id,
            role="assistant",
            kind="assistant",
            content=content,
        )

    def record_thinking(
        self,
        session_id: str,
        content: str,
    ) -> int:
        return self.store.sessions.add_message(
            session_id=session_id,
            role="assistant",
            kind="thinking",
            content=content,
        )

    def record_tool_call(
        self,
        session_id: str,
        name: str,
        args: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> int:
        args_preview = json.dumps(args, ensure_ascii=False)
        content = f"调用工具 {name}({args_preview})"
        return self.store.sessions.add_message(
            session_id=session_id,
            role="assistant",
            kind="tool_call",
            content=content,
            tool_name=name,
            tool_args=args,
            tool_call_id=tool_call_id,
        )

    def _persist_large_tool_result(
        self,
        session_id: str,
        tool_call_id: str,
        content: str,
    ) -> str:
        """将超大工具结果写入磁盘，返回文件路径。"""
        result_dir = USER_DATA_DIR / "tool_results" / session_id
        result_dir.mkdir(parents=True, exist_ok=True)
        filepath = result_dir / f"{tool_call_id or 'unknown'}.txt"
        filepath.write_text(content, encoding="utf-8")
        return str(filepath)

    def format_large_tool_result(
        self,
        session_id: str,
        tool_call_id: str,
        result: str,
    ) -> str:
        """对超大工具结果持久化到磁盘，返回适合给模型/DB 存储的格式化内容。

        规则：
          - 结果 ≤ MAX_TOOL_RESULT_CHARS → 原样返回
          - 结果 > MAX_TOOL_RESULT_CHARS → 写入磁盘，返回 前2000字符预览 + 文件路径 + 总字符数
        """
        if len(result) <= MAX_TOOL_RESULT_CHARS or not tool_call_id:
            return result

        filepath = self._persist_large_tool_result(session_id, tool_call_id, result)
        preview = result[:2000]
        self.logger.info(
            "工具结果超大已持久化: session_id=%s tool_call_id=%s chars=%s path=%s",
            session_id,
            tool_call_id,
            len(result),
            filepath,
        )
        return (
            f"{preview}\n"
            f"...（完整结果已保存到: {filepath}，共 {len(result)} 字符）"
        )

    def record_tool_result(
        self,
        session_id: str,
        name: str,
        result: str,
        llm: Any | None = None,
        tool_call_id: str | None = None,
    ) -> int:
        content = self.format_large_tool_result(session_id, tool_call_id, result)
        message_id = self.store.sessions.add_message(
            session_id=session_id,
            role="tool",
            kind="tool_result",
            content=content,
            tool_name=name,
            tool_call_id=tool_call_id,
        )
        return message_id

    def _trigger_async_compact(
        self,
        session_id: str,
        all_messages: list[dict[str, Any]],
        llm: Any,
    ) -> None:
        """触发异步压缩任务，不阻塞当前请求。"""
        if session_id in self._compressing_sessions:
            return

        keep_target = KEEP_TOKENS
        kept_tokens = 0
        split_idx = 0
        for i in range(len(all_messages) - 1, -1, -1):
            msg_tokens = self._estimate_message_tokens(all_messages[i])
            if kept_tokens + msg_tokens > keep_target:
                split_idx = i + 1
                break
            kept_tokens += msg_tokens
        else:
            split_idx = 0

        candidates = all_messages[:split_idx]
        # 至少保留最近 2 条消息作为兜底
        min_keep = 2
        if len(candidates) >= len(all_messages) - min_keep:
            return

        # 确保截取的是完整对话轮次
        while candidates and candidates[-1]["role"] == "user":
            candidates = candidates[:-1]
        if not candidates:
            return

        self._compressing_sessions.add(session_id)
        self.logger.info(
            "启动异步压缩: session_id=%s candidate_messages=%s",
            session_id,
            len(candidates),
        )
        if self.on_compact_start:
            try:
                self.on_compact_start()
            except Exception:
                self.logger.exception("on_compact_start 回调异常")

        def on_done(sid: str, ok: bool) -> None:
            self._on_compact_finished(sid, ok)

        thread = AsyncCompactThread(
            session_id=session_id,
            messages=candidates,
            manager=self,
            llm=llm,
            on_finished=on_done,
        )
        with self._threads_lock:
            self._active_compact_threads.append(thread)
        thread.start()

    def _on_compact_finished(self, session_id: str, success: bool) -> None:
        """异步压缩完成后的回调。"""
        self._compressing_sessions.discard(session_id)
        with self._threads_lock:
            for t in self._active_compact_threads[:]:
                if t.session_id == session_id:
                    self._active_compact_threads.remove(t)
                    break
        if success:
            self.logger.info("异步压缩成功: session_id=%s", session_id)
        else:
            self.logger.warning("异步压缩失败: session_id=%s", session_id)
        if self.on_compact_end:
            try:
                self.on_compact_end()
            except Exception:
                self.logger.exception("on_compact_end 回调异常")

    def check_and_compact_async(
        self,
        session_id: str,
        llm: Any,
        recent_dialogue: list[dict[str, Any]] | None = None,
    ) -> None:
        """检查 session 上下文大小，超过阈值则触发异步压缩。"""
        if not llm or session_id in self._compressing_sessions:
            return

        if recent_dialogue is None:
            latest_summary = self.store.summaries.get_latest_summary(session_id)
            after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0

            recent_dialogue = self.store.sessions.get_messages_since(
                session_id=session_id,
                after_message_id=after_message_id,
            )
            recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        total_tokens = sum(self._estimate_message_tokens(m) for m in recent_dialogue)
        if total_tokens > COMPACT_THRESHOLD:
            self._trigger_async_compact(session_id, recent_dialogue, llm)
            self.logger.info(
                "触发异步压缩: session_id=%s total_tokens=%s threshold=%s",
                session_id,
                total_tokens,
                COMPACT_THRESHOLD,
            )

    def build_prompt_messages(
        self,
        session_id: str,
        system_prompt: str,
        user_input: str,
        llm: Any,
    ) -> list[dict[str, str]]:
        # 加载最新摘要（一个 session 最多一份总摘要）
        latest_summary = self.store.summaries.get_latest_summary(session_id)
        after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0
        combined_summary_text = latest_summary["summary_text"] if latest_summary else ""

        # 取所有消息（包括 tool_call/tool_result/thinking）
        recent_dialogue = self.store.sessions.get_messages_since(
            session_id=session_id,
            after_message_id=after_message_id,
        )

        # Layer 2: 清除非最近轮次的 compactable 工具结果内容
        recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        # 检查是否需要触发异步压缩
        self.check_and_compact_async(session_id, llm, recent_dialogue=recent_dialogue)

        # 读取文件化长期记忆
        global_memory = self.file_store.read("global")
        project_memory = self.file_store.read("project")

        # 全量注入 skill，按 token 长度降级
        skills = self.skill_store.list_all()
        skill_text = "\n".join(f"- {s['name']}：{s['description']}" for s in skills)
        estimated_tokens = len(_tiktoken_enc.encode(skill_text))
        if estimated_tokens > SKILL_MAX_TOKENS:
            skills = [{"name": s["name"], "description": ""} for s in skills]
            self.logger.info(
                "Skill 全量注入(仅名称): count=%s est_tokens=%s", len(skills), estimated_tokens
            )
        else:
            self.logger.info(
                "Skill 全量注入: count=%s est_tokens=%s", len(skills), estimated_tokens
            )

        messages = build_context(
            system_prompt=system_prompt,
            user_input="",
            session_summary=combined_summary_text,
            global_memory=global_memory,
            project_memory=project_memory,
            skills=skills,
            recent_messages=recent_dialogue,
        )
        self.logger.info(
            "构建上下文: session_id=%s summaries=%s recent_messages=%s global_chars=%s project_chars=%s skills=%s",
            session_id,
            1 if latest_summary else 0,
            len(recent_dialogue),
            len(global_memory),
            len(project_memory),
            len(skills),
        )
        return messages

    @staticmethod
    def _estimate_message_tokens(msg: dict[str, Any]) -> int:
        content = msg.get("content", "") or ""
        return max(1, len(_tiktoken_enc.encode(content)))

    def _clear_old_tool_results(
        self,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """对幂等工具的重复调用（同参数），只保留最后一次结果。"""
        # 建立 tool_call_id → 参数签名 的映射
        call_args: dict[str, str] = {}
        for msg in messages:
            if msg.get("kind") == "tool_call" and msg.get("tool_name") in DEDUP_TOOLS:
                args_key = json.dumps(msg.get("tool_args", {}), ensure_ascii=False, sort_keys=True)
                call_args[msg.get("tool_call_id", "")] = f"{msg['tool_name']}:{args_key}"

        # 找出每个参数签名最后一次出现的 tool_call_id
        last_seen: dict[str, str] = {}
        for msg in messages:
            if msg.get("kind") == "tool_result":
                call_id = msg.get("tool_call_id", "")
                if call_id in call_args:
                    last_seen[call_args[call_id]] = call_id

        # 替换非最后一次的结果
        result = []
        cleared_count = 0
        for msg in messages:
            call_id = msg.get("tool_call_id", "")
            if (
                msg.get("kind") == "tool_result"
                and call_id in call_args
                and call_id != last_seen.get(call_args[call_id])
            ):
                cleared = dict(msg)
                cleared["content"] = "[重复调用已清除]"
                result.append(cleared)
                cleared_count += 1
            else:
                result.append(msg)

        if cleared_count:
            self.logger.info("清除重复工具结果: count=%s", cleared_count)
        return result

    def close(self) -> None:
        self._closed = True
        self.store.close()

    def set_tool_registry(self, tool_registry) -> None:
        self.tool_registry = tool_registry

    def run_skill_script(
        self,
        skill_name: str,
        script_name: str,
        args: dict[str, Any] | None = None,
    ) -> str:
        script_path = self.skill_store.get_script_path(skill_name, script_name)
        if not script_path:
            return f"脚本不存在或路径不合法: {skill_name}/{script_name}"

        env = os.environ.copy()
        env["SELP_SCRIPT_ARGS"] = json.dumps(args or {}, ensure_ascii=False)
        env["PYTHONIOENCODING"] = "utf-8"

        self.logger.info(
            "执行 skill 脚本: skill=%s script=%s args=%s",
            skill_name,
            script_name,
            json.dumps(args or {}, ensure_ascii=False),
        )
        try:
            result = subprocess.run(
                [sys.executable, str(script_path)],
                capture_output=True,
                timeout=60,
                cwd=str(script_path.parent),
                env=env,
            )
        except subprocess.TimeoutExpired:
            return f"脚本执行超时 (60s): {script_name}"
        except Exception as exc:
            self.logger.exception("执行 skill 脚本异常")
            return f"脚本执行失败: {exc}"

        output = f"[exit_code={result.returncode}]"
        stdout = result.stdout.decode("utf-8", errors="replace").strip()
        if stdout:
            output += f"\n{stdout}"
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if stderr:
            output += f"\n[stderr]\n{stderr}"
        return output

    def list_sessions(self, limit: int = 10) -> list[dict[str, Any]]:
        return self.store.sessions.list_sessions(limit=limit)

    def list_skills(self) -> list[dict[str, str]]:
        return self.skill_store.list_all()

    def get_skill_info(self, name: str) -> dict[str, Any] | None:
        return self.skill_store.get_by_name(name)

    def delete_skill(self, name: str) -> bool:
        return self.skill_store.delete(name)

    def update_session_title(self, session_id: str, title: str) -> None:
        self.store.sessions.update_title(session_id, title)

    def get_last_session(self) -> dict[str, Any] | None:
        return self.store.sessions.get_last_session()

    def delete_session(self, session_id: str) -> bool:
        # 清理该 session 的持久化工具结果
        tool_result_dir = USER_DATA_DIR / "tool_results" / session_id
        if tool_result_dir.exists():
            shutil.rmtree(tool_result_dir)
            self.logger.info("清理工具结果: session_id=%s", session_id)
        return self.store.sessions.delete_session(session_id)

    def _summarize_messages(
        self,
        messages: list[dict[str, Any]],
        llm: Any,
        existing_summary: str = "",
    ) -> str:
        # 过滤掉 thinking 消息，thinking 是推理过程，对摘要不产生价值
        filtered = [m for m in messages if m.get("kind") != "thinking"]

        # 把 tool_call / tool_result 也纳入压缩，格式与对话上下文保持一致
        lines: list[str] = []
        for m in filtered:
            kind = m.get("kind")
            if kind == "tool_call":
                args = json.dumps(m.get("tool_args", {}), ensure_ascii=False)
                lines.append(f"助手[调用 {m.get('tool_name', '')}]: {args}")
            elif kind == "tool_result":
                lines.append(f"工具[{m.get('tool_name', '')}]返回: {m['content']}")
            else:
                prefix = "用户" if m.get("role") == "user" else "助手"
                lines.append(f"{prefix}: {m['content']}")
        dialogue_text = "\n\n".join(lines)

        if existing_summary and existing_summary.strip():
            merge_hint = (
                "你是一位对话摘要专家。以下分为两部分：\n"
                "【第一部分】是之前已经压缩好的历史总摘要；\n"
                "【第二部分】是从上次压缩结束后到现在的新对话内容。\n"
                "请将两部分合并，生成一份信息完整、时序连续的新总摘要。\n\n"
                "要求：\n"
                "1)保留用户的主要意图、需求和关键决策；\n"
                "2)保留助手的关键回复、结论或执行结果；\n"
                "3)保留重要的背景信息、参数和文件路径；\n"
                "4)去除重复、啰嗦或已确认的内容，避免信息冗余；\n"
                "5)无意义的内容，不需要记录；\n"
                "用中文输出，尽量详细完整但不要重复，不要添加任何格式标记。\n\n"
                f"【第一部分：旧总摘要】\n{existing_summary.strip()}\n\n"
                f"【第二部分：新对话】\n{dialogue_text}"
            )
            prompt_content = f"请合并生成新的总摘要：\n\n{merge_hint}"
        else:
            prompt_content = (
                f"你是一位对话摘要专家。请将以下对话历史总结成一段信息完整的摘要。\n"
                f"要求：\n"
                f"1)保留用户的主要意图、需求和关键决策；\n"
                f"2)保留助手的关键回复、结论或执行结果；\n"
                f"3)保留重要的背景信息、参数和文件路径；\n"
                f"4)去除重复、啰嗦或已确认的内容，避免信息冗余。\n"
                f"5)无意义的内容，不需要记录；\n"
                f"用中文输出，尽量详细完整但不要重复，不要添加任何格式标记。\n\n"
                f"请总结以下对话：\n\n{dialogue_text}"
            )

        prompt_messages = [
            {
                "role": "system",
                "content": "你是一位严谨的中文摘要专家，始终输出信息完整、简洁不重复的摘要。",
            },
            {
                "role": "user",
                "content": prompt_content,
            },
        ]
        summary = llm.complete_text(
            messages=prompt_messages,
            temperature=0.3,
            max_tokens=5000,
        )
        self.logger.info("LLM 生成会话摘要: length=%s", len(summary))
        return f"以下是当前会话较早阶段的压缩摘要，请后续基于该摘要继续对话：\n{summary.strip()}"


