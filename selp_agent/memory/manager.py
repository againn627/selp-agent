"""记忆管理器：统一处理写入、检索、压缩和上下文构建。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal

from ..agent.context import build_context
from ..config import USER_DATA_DIR, COMPACT_THRESHOLD, KEEP_TOKENS
from ..logging_utils import get_logger
from .file_memory import MemoryFileStore
from .skill_store import SkillFileStore
from .store import MemoryStore


# 工具结果持久化阈值：超过此字符数则写入磁盘
MAX_TOOL_RESULT_CHARS = 20_000

# 可清除历史结果的工具列表（参考 Claude Code 的 COMPACTABLE_TOOLS）
COMPACTABLE_TOOLS = {
    "read_file",
    "web_fetch",
    "list_files",
    "run_shell",
    "read_skill_readme",
    "run_skill_script",
}


class AsyncCompactThread(QThread):
    """后台异步压缩线程：调用 LLM 生成摘要，不阻塞主请求。"""

    # 使用独立信号名，避免覆盖 QThread.finished
    compact_finished = Signal(str, bool)  # session_id, success

    def __init__(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        manager: MemoryManager,
        llm: Any,
    ):
        super().__init__()
        self.session_id = session_id
        self.messages = messages
        self.manager = manager
        self.llm = llm

    def run(self) -> None:
        try:
            if getattr(self.manager, "_closed", False):
                return
            summary_text = self.manager._summarize_messages(self.messages, llm=self.llm)
            source_until_message_id = self.messages[-1]["id"]
            self.manager.store.summaries.add_summary(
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
            self.compact_finished.emit(self.session_id, True)
        except Exception:
            self.manager.logger.exception("异步压缩失败")
            self.compact_finished.emit(self.session_id, False)


class MemoryManager:
    def __init__(
        self,
        db_path: str | None = None,
        store: MemoryStore | None = None,
        compact_threshold: int = 24,
        reserve_recent: int = 8,
        recent_dialogue_limit: int = 12,
        max_context_tokens: int = 50000,
    ):
        self.store = store or MemoryStore(db_path=db_path)
        self.file_store = MemoryFileStore(max_chars=2000)
        self.skill_store = SkillFileStore()
        self.compact_threshold = compact_threshold
        self.reserve_recent = reserve_recent
        self.recent_dialogue_limit = recent_dialogue_limit
        self.max_context_tokens = max_context_tokens
        self.logger = get_logger("selp_agent.memory.manager")
        self.tool_registry = None
        self.current_session_id: str | None = None
        # 正在异步压缩中的 session 集合，防止并发压缩
        self._compressing_sessions: set[str] = set()
        # 保存活跃异步压缩线程的引用，防止 QThread 被 GC 时底层线程仍在运行导致崩溃
        self._active_compact_threads: list[AsyncCompactThread] = []
        # 压缩回调：供 loop.py 连接 UI 信号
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
        args_preview = json.dumps(args, ensure_ascii=False)[:1000]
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

    def _extract_search_keywords(
        self,
        query: str,
        recent_dialogue: list[dict],
        llm: Any,
    ) -> list[str]:
        if not query:
            return []

        context_text = ""
        if recent_dialogue:
            lines = []
            for msg in recent_dialogue[-4:]:
                role = "用户" if msg["role"] == "user" else "助手"
                lines.append(f"{role}: {msg['content']}")
            context_text = "最近对话：\n" + "\n".join(lines) + "\n\n"

        prompt = (
            f"{context_text}"
            f"你是关键词提取专家。请从以下用户问题中提取 3-8 个核心搜索关键词，"
            f"用于在数据库中检索相关资源、记忆和技能。考虑同义词、别名和技术术语。\n\n"
            f"用户问题：{query}\n\n"
            f"只返回 JSON 字符串数组，如 [\"禅道\", \"Zentao\", \"登录\", \"认证\"]。"
            f"如果没有明确关键词，返回 []。"
        )

        try:
            raw = llm.complete_text(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=150,
            )
            self.logger.info("关键词提取原始响应: %s", raw)
            cleaned = raw.strip()
            # 去除 markdown 代码块
            if cleaned.startswith("```"):
                cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
            if cleaned.endswith("```"):
                cleaned = cleaned.rsplit("\n", 1)[0] if "\n" in cleaned else cleaned[:-3]
            cleaned = cleaned.strip()
            if not cleaned:
                return [query]
            # 提取第一个 JSON 数组
            match = re.search(r"\[.*?\]", cleaned, re.DOTALL)
            if match:
                cleaned = match.group(0)
            keywords = json.loads(cleaned)
            self.logger.info("关键词提取: query=%s keywords=%s", query[:80], keywords)
            if isinstance(keywords, list):
                return [str(k).strip() for k in keywords if str(k).strip()]
        except Exception:
            self.logger.exception("关键词提取失败，回退到原 query")

        return [query]

    def _semantic_rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        descriptions: list[str],
        llm: Any,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        if not candidates or len(candidates) <= top_k:
            return candidates[:top_k]

        lines = [f"{i}. {desc}" for i, desc in enumerate(descriptions)]

        prompt = (
            f"你是语义相关性判断器。请根据用户查询，从以下候选条目中选出最相关的最多 {top_k} 个条目的编号。\n\n"
            f"用户查询：{query}\n\n"
            f"候选条目：\n{chr(10).join(lines)}\n\n"
            f"只返回 JSON 数组，例如 [0, 2]。如果没有相关的，返回 []。"
        )

        try:
            raw = llm.complete_text(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=100,
            )
            self.logger.info("语义重排原始响应: %s", raw)
            cleaned = raw.strip()
            if not cleaned:
                return candidates[:top_k]
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                selected = [candidates[idx] for idx in parsed if 0 <= idx < len(candidates)]
                if selected:
                    self.logger.info("语义重排结果: names=%s", [s["name"] for s in selected])
                    return selected[:top_k]
        except Exception:
            self.logger.exception("语义重排失败，回退到关键词排序")

        return candidates[:top_k]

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

        thread = AsyncCompactThread(
            session_id=session_id,
            messages=candidates,
            manager=self,
            llm=llm,
        )
        self._active_compact_threads.append(thread)
        thread.compact_finished.connect(self._on_compact_finished)
        thread.start()

    def _on_compact_finished(self, session_id: str, success: bool) -> None:
        """异步压缩完成后的回调。"""
        self._compressing_sessions.discard(session_id)
        # 清理已完成的线程引用，避免内存泄漏
        for t in self._active_compact_threads[:]:
            if t.session_id == session_id:
                self._active_compact_threads.remove(t)
                t.deleteLater()
                break
        if success:
            self.logger.info("异步压缩成功: session_id=%s", session_id)
        else:
            self.logger.warning("异步压缩失败: session_id=%s", session_id)

    def check_and_compact_async(self, session_id: str, llm: Any) -> None:
        """检查 session 上下文大小，超过阈值则触发异步压缩。"""
        if not llm or session_id in self._compressing_sessions:
            return

        all_summaries = self.store.summaries.get_all_summaries(session_id)
        latest_summary = all_summaries[-1] if all_summaries else None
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
        # 加载所有历史摘要，按时间正序拼接
        all_summaries = self.store.summaries.get_all_summaries(session_id)
        latest_summary = all_summaries[-1] if all_summaries else None
        after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0

        # 拼接所有摘要文本
        combined_summary_text = ""
        if all_summaries:
            parts = []
            for s in all_summaries:
                parts.append(s["summary_text"])
            combined_summary_text = "\n\n---\n\n".join(parts)

        # 取所有消息（包括 tool_call/tool_result/thinking）
        recent_dialogue = self.store.sessions.get_messages_since(
            session_id=session_id,
            after_message_id=after_message_id,
        )

        # Layer 2: 清除非最近轮次的 compactable 工具结果内容
        recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        # 检查是否需要触发异步压缩（根据项目类型决定阈值）
        total_tokens = sum(self._estimate_message_tokens(m) for m in recent_dialogue)
        if total_tokens > COMPACT_THRESHOLD:
            self.check_and_compact_async(session_id, llm)

        keywords = self._extract_search_keywords(user_input, recent_dialogue, llm)

        # 读取文件化长期记忆
        global_memory = self.file_store.read("global")
        project_memory = self.file_store.read("project")

        skills = self.skill_store.find_relevant(
            query=user_input, tokens=keywords, limit=15
        )
        skill_descs = [
            f"[技能] {m['name']}：{m['description'][:80]}" for m in skills
        ]
        skills = self._semantic_rerank(
            user_input, skills, skill_descs, llm, top_k=5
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
            len(all_summaries),
            len(recent_dialogue),
            len(global_memory),
            len(project_memory),
            len(skills),
        )
        return messages

    @staticmethod
    def _estimate_message_tokens(msg: dict[str, Any]) -> int:
        content = msg.get("content", "") or ""
        if msg.get("kind") == "tool_result" and content and content[0] in ("{", "["):
            return max(1, len(content) // 2)
        return max(1, len(content) // 4)

    def _clear_old_tool_results(
        self,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """保留最近1轮工具调用结果，更早的历史结果替换为清除标记。"""
        # 找到最后一条 user 消息（最新一轮的起始）
        last_user_idx = -1
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].get("kind") == "user":
                last_user_idx = i
                break

        if last_user_idx < 0:
            return messages

        cleared_count = 0
        result = []
        for i, msg in enumerate(messages):
            if (
                msg.get("kind") == "tool_result"
                and msg.get("tool_name") in COMPACTABLE_TOOLS
                and i < last_user_idx
            ):
                # 只清除内容，保留工具调用记录和 ID
                cleared = dict(msg)
                cleared["content"] = "[历史工具结果已清除]"
                result.append(cleared)
                cleared_count += 1
            else:
                result.append(msg)

        if cleared_count:
            self.logger.info("清除旧工具结果: count=%s", cleared_count)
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

        import json
        import os
        import subprocess
        import sys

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

    def get_skill_readme(self, name: str) -> str:
        return self.skill_store.get_readme(name)

    def delete_skill(self, name: str) -> bool:
        return self.skill_store.delete(name)

    def update_session_title(self, session_id: str, title: str) -> None:
        self.store.sessions.update_title(session_id, title)

    def get_last_session(self) -> dict[str, Any] | None:
        return self.store.sessions.get_last_session()

    def delete_session(self, session_id: str) -> bool:
        # 清理该 session 的文件备份
        backup_dir = USER_DATA_DIR / "file_backups" / session_id
        if backup_dir.exists():
            import shutil
            shutil.rmtree(backup_dir)
            self.logger.info("清理文件备份: session_id=%s", session_id)
        return self.store.sessions.delete_session(session_id)

    def backup_file_before_write(self, session_id: str, tool_call_id: str, path: str) -> None:
        """在执行写文件/编辑文件前备份原始文件，用于回滚时还原。"""
        if not path or not os.path.exists(path):
            return
        backup_dir = USER_DATA_DIR / "file_backups" / session_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        import shutil
        backup_file = backup_dir / f"{tool_call_id}.bak"
        if not backup_file.exists():
            shutil.copy2(path, str(backup_file))
            # 保存原始路径映射
            mapping_path = backup_dir / "mapping.json"
            mapping: dict[str, str] = {}
            if mapping_path.exists():
                mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
            mapping[tool_call_id] = path
            mapping_path.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
            self.logger.info("文件已备份: path=%s tool_call_id=%s", path, tool_call_id)

    def _restore_files_on_rollback(self, session_id: str, keep_until_id: int) -> int:
        """还原被回滚消息范围内写过的文件，返回还原的文件数。"""
        backup_dir = USER_DATA_DIR / "file_backups" / session_id
        mapping_path = backup_dir / "mapping.json"
        if not mapping_path.exists():
            return 0
        mapping: dict[str, str] = json.loads(mapping_path.read_text(encoding="utf-8"))
        # 获取被删除的消息
        deleted_calls = self.store.sessions.get_messages_since(session_id, after_message_id=keep_until_id)
        restored = 0
        import shutil
        for msg in deleted_calls:
            if msg.get("kind") == "tool_call" and msg.get("tool_name") in ("write_file", "edit_file"):
                tc_id = msg.get("tool_call_id", "")
                if tc_id and tc_id in mapping:
                    backup_file = backup_dir / f"{tc_id}.bak"
                    if backup_file.exists():
                        original_path = mapping[tc_id]
                        shutil.copy2(str(backup_file), original_path)
                        restored += 1
                        self.logger.info("文件已还原: path=%s tool_call_id=%s", original_path, tc_id)
        return restored

    def rollback_to_message(self, session_id: str, keep_until_id: int) -> dict:
        """回滚到指定位置，删除 keep_until_id 之后的所有数据。

        执行操作：
          1. 还原被删除消息范围内的文件修改
          2. 删除 id > keep_until_id 的所有消息
          3. 删除 source_until_message_id > keep_until_id 的摘要

        返回: 包含操作统计的 dict。
        """
        restored_files = self._restore_files_on_rollback(session_id, keep_until_id)
        deleted_msgs = self.store.sessions.delete_messages_after(session_id, keep_until_id)
        deleted_summaries = self.store.summaries.delete_summaries_after(session_id, keep_until_id)
        # 如果有正在进行的压缩，取消
        self._compressing_sessions.discard(session_id)
        self.logger.info(
            "回滚完成: session_id=%s keep_until_id=%s deleted_msgs=%s deleted_summaries=%s restored_files=%s",
            session_id, keep_until_id, deleted_msgs, deleted_summaries, restored_files,
        )
        return {
            "deleted_messages": deleted_msgs,
            "deleted_summaries": deleted_summaries,
            "restored_files": restored_files,
        }

    def _summarize_messages(
        self,
        messages: list[dict[str, Any]],
        llm: Any,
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

        prompt_messages = [
            {
                "role": "system",
                "content": (
                    "你是一位对话摘要专家。请将以下对话历史总结成一段信息完整的摘要。"
                    "要求："
                    "1)保留用户的主要意图、需求和关键决策；"
                    "2)保留助手的关键回复、结论或执行结果；"
                    "3)保留重要的背景信息、参数和文件路径；"
                    "4)去除重复、啰嗦或已确认的内容，避免信息冗余。"
                    "5)无意义的内容，不需要记录；"
                    "用中文输出，尽量详细完整但不要重复，不要添加任何格式标记。"
                ),
            },
            {
                "role": "user",
                "content": f"请总结以下对话：\n\n{dialogue_text}",
            },
        ]
        summary = llm.complete_text(
            messages=prompt_messages,
            temperature=0.3,
            max_tokens=5000,
        )
        self.logger.info("LLM 生成会话摘要: length=%s", len(summary))
        return f"以下是当前会话较早阶段的压缩摘要，请后续基于该摘要继续对话：\n{summary.strip()}"


