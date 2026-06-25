"""记忆管理器：统一处理写入、检索、压缩和上下文构建。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal

from ..agent.context import build_context
from ..config import USER_DATA_DIR, get_type_config
from ..logging_utils import get_logger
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
    "read_scene_memory",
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
        self.skill_store = SkillFileStore()
        self.compact_threshold = compact_threshold
        self.reserve_recent = reserve_recent
        self.recent_dialogue_limit = recent_dialogue_limit
        self.max_context_tokens = max_context_tokens
        self.logger = get_logger("selp_agent.memory.manager")
        self.tool_registry = None
        self.current_session_id: str | None = None
        self._project_type: str = "common"
        # 每 session 的对话轮次计数，用于每3轮触发记忆提炼
        self._session_turn_counter: dict[str, int] = {}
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
        message_id = self.store.sessions.add_message(
            session_id=session_id,
            role="assistant",
            kind="assistant",
            content=content,
        )
        # 每3轮尝试提取长期记忆（后台线程执行，避免阻塞 UI）
        self._session_turn_counter[session_id] = self._session_turn_counter.get(session_id, 0) + 1
        if self._session_turn_counter[session_id] >= 3:
            self._session_turn_counter[session_id] = 0
            self.extract_memories_async(session_id, llm=llm)
        return message_id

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

        type_cfg = get_type_config(self._project_type)
        keep_target = type_cfg["keep_tokens"]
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
        type_cfg = get_type_config(self._project_type)
        if total_tokens > type_cfg["compact_threshold"]:
            self._trigger_async_compact(session_id, recent_dialogue, llm)
            self.logger.info(
                "触发异步压缩: session_id=%s total_tokens=%s project_type=%s threshold=%s",
                session_id,
                total_tokens,
                self._project_type,
                type_cfg["compact_threshold"],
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
        type_cfg = get_type_config(self._project_type)
        if total_tokens > type_cfg["compact_threshold"]:
            self.check_and_compact_async(session_id, llm)

        keywords = self._extract_search_keywords(user_input, recent_dialogue, llm)

        # 分类型检索长期记忆
        # 小数据类：全量读取（user_profile / preference / interaction_feedback）
        small_data = self.store.long_term.find_small_data_memories()
        # 场景上下文：关键词检索，初筛保留15条
        scene_context = self.store.long_term.find_scene_context(
            query=user_input,
            tokens=keywords,
            limit=15,
        )
        # 语义筛选 scene_context，取 top 5
        scene_descs = [
            f"[记忆] {m['title']}：{m['content'][:80]}" for m in scene_context
        ]
        scene_context = self._semantic_rerank(
            user_input, scene_context, scene_descs, llm, top_k=5
        )

        long_term_memories = small_data + scene_context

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
            long_term_memories=long_term_memories,
            skills=skills,
            recent_messages=recent_dialogue,
        )
        self.logger.info(
            "构建上下文: session_id=%s summaries=%s recent_messages=%s long_term=%s skills=%s",
            session_id,
            len(all_summaries),
            len(recent_dialogue),
            len(long_term_memories),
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
        """清除非最近轮次的 compactable 工具结果内容，保留调用记录。"""
        # 找到最近一条 assistant 消息（含 tool_calls 的轮次）的位置
        last_assistant_idx = -1
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].get("kind") == "assistant":
                last_assistant_idx = i
                break

        if last_assistant_idx < 0:
            return messages

        cleared_count = 0
        result = []
        for i, msg in enumerate(messages):
            if (
                msg.get("kind") == "tool_result"
                and msg.get("tool_name") in COMPACTABLE_TOOLS
                and i < last_assistant_idx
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

    def set_project_type(self, project_type: str) -> None:
        self._project_type = project_type
        type_cfg = get_type_config(project_type)
        self.logger.info(
            "项目类型设为 %s: compact_threshold=%s keep_tokens=%s",
            project_type,
            type_cfg["compact_threshold"],
            type_cfg["keep_tokens"],
        )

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
          4. 重置 memory_scanned_until 指针（不超过 keep_until_id）

        返回: 包含操作统计的 dict。
        """
        restored_files = self._restore_files_on_rollback(session_id, keep_until_id)
        deleted_msgs = self.store.sessions.delete_messages_after(session_id, keep_until_id)
        deleted_summaries = self.store.summaries.delete_summaries_after(session_id, keep_until_id)
        self.store.sessions.update_memory_scanned_until(session_id, keep_until_id)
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

    # ------------------------------------------------------------------
    # 长期记忆被动提取
    # ------------------------------------------------------------------

    def extract_memories_async(
        self,
        session_id: str,
        llm: Any | None = None,
        force: bool = False,
    ) -> None:
        """在后台线程中异步提取长期记忆，不阻塞调用方。"""
        if not llm:
            return
        self.logger.info(
            "启动后台记忆提取: session_id=%s force=%s", session_id, force
        )
        threading.Thread(
            target=self._extract_memories_worker,
            args=(session_id, llm, force),
            daemon=True,
        ).start()

    def _extract_memories_worker(
        self,
        session_id: str,
        llm: Any,
        force: bool,
    ) -> None:
        """记忆提取后台线程的实际执行体。"""
        try:
            if self._closed:
                return
            result = self._maybe_extract_memories(session_id, llm=llm, force=force)
            self.logger.info(
                "后台记忆提取完成: session_id=%s result=%s", session_id, result
            )
        except Exception:
            self.logger.exception("后台记忆提取失败: session_id=%s", session_id)

    def _maybe_extract_memories(
        self,
        session_id: str,
        llm: Any | None = None,
        force: bool = False,
    ) -> bool:
        if not llm:
            return False

        after_id = self.store.sessions.get_memory_scanned_until(session_id)
        messages = self.store.sessions.get_messages_since(
            session_id, after_message_id=after_id, limit=6
        )
        # 没有消息时直接返回
        if not messages:
            return False

        # 非强制模式下，至少要有4条（近一轮完整对话）才值得提炼
        if not force and len(messages) < 4:
            self.store.sessions.update_memory_scanned_until(session_id, messages[-1]["id"])
            return False

        candidate = self._extract_candidate_from_messages(messages, llm)
        if not candidate:
            # 没有可提取的，推进指针
            self.store.sessions.update_memory_scanned_until(session_id, messages[-1]["id"])
            return False

        tags = candidate.get("tags") or []
        existing = self.store.long_term.search_for_dedup(
            candidate["memory_type"], tags, limit=10
        )
        action = self._llm_judge_memory_action(candidate, existing, llm)

        if action["action"] == "create":
            self.store.long_term.add_memory(
                memory_type=candidate["memory_type"],
                title=candidate["title"],
                content=candidate["content"],
                tags=tags,
                importance=candidate.get("importance", 50),
            )
        elif action["action"] == "update":
            new_tags = self._extract_tags_from_content(
                candidate["memory_type"],
                candidate.get("title", ""),
                candidate["content"],
                llm,
            )
            self.store.long_term.update_memory(
                action["target_id"],
                title=candidate.get("title"),
                content=candidate["content"],
                tags=new_tags,
                importance=candidate.get("importance", 50),
            )
        elif action["action"] == "merge":
            merged_content = action.get("merged_content", candidate["content"])
            new_tags = self._extract_tags_from_content(
                candidate["memory_type"],
                candidate.get("title", ""),
                merged_content,
                llm,
            )
            # 读取现有 tags 并合并去重
            existing_row = self.store.long_term.db.fetchone(
                "SELECT tags_json FROM long_term_memories WHERE id = ?",
                (action["target_id"],)
            )
            existing_tags = json.loads(existing_row["tags_json"] or "[]") if existing_row else []
            merged_tags = list(dict.fromkeys(existing_tags + new_tags))
            self.store.long_term.update_memory(
                action["target_id"],
                content=merged_content,
                tags=merged_tags,
                importance=candidate.get("importance", 50),
            )
        # ignore 时不操作

        self.store.sessions.update_memory_scanned_until(session_id, messages[-1]["id"])
        return True

    def _extract_candidate_from_messages(
        self,
        messages: list[dict[str, Any]],
        llm: Any,
    ) -> dict[str, Any] | None:
        """让 LLM 从消息中提取候选长期记忆。返回 None 表示没有值得提取的。"""
        dialogue_text = "\n\n".join(
            f"{'用户' if m['role'] == 'user' else '助手'}: {m['content']}"
            for m in messages
        )
        prompt = (
            "你是记忆提炼专家。请从以下对话片段中提取值得长期保存的信息。"
            "只提取用户明确表达过或多次体现过的内容，不要推测。\n\n"
            "可提取的4类记忆：\n"
            "1. user_profile - 用户身份、背景、长期目标\n"
            "2. preference - 表达风格、交互偏好\n"
            "3. interaction_feedback - 用户纠正或确认的通用行为准则（最重要）。"
            "注意：如果用户纠正的是某个具体工具/文件/skill的名称、路径或参数，"
            "这类一次性配置修正不要记录，因为相关文件已被更新，后续不会再用到旧信息。\n"
            "4. scene_context - 用户当前的生活/工作/学习场景上下文\n\n"
            "提取规则：\n"
            "- 必须是跨会话仍然成立的信息\n"
            "- interaction_feedback 类必须包含：规则本身、Why、适用场景\n"
            "- 如果用户明确说'记住这个'，优先提取\n"
            "- 不要提取临时状态、一次性查询结果、敏感信息、一次性配置修正\n\n"
            "importance 评分标准（0-100）：\n"
            "- 90-100：用户明确说'记住这个'、核心身份/目标、涉及安全/隐私\n"
            "- 70-80：重要偏好、长期习惯、高频使用的工作流\n"
            "- 50-60：一般性上下文、临时项目信息\n"
            "- 30-40：弱相关、可替代的信息\n\n"
            "输出JSON，没有则输出null：\n"
            '{"memory_type": "interaction_feedback", "title": "简短标题", "content": "详细内容", "tags": ["标签"], "importance": 70}\n\n'
            f"对话片段：\n{dialogue_text}"
        )
        try:
            raw = llm.complete_text(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
                max_tokens=800,
            )
            raw = raw.strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[1] if "\n" in raw else ""
            if raw.endswith("```"):
                raw = raw.rsplit("\n", 1)[0] if "\n" in raw else raw[:-3]
            raw = raw.strip()
            if raw == "null" or raw == "None":
                return None
            candidate = json.loads(raw)
            if not isinstance(candidate, dict):
                return None
            if candidate.get("memory_type") not in (
                "user_profile",
                "preference",
                "interaction_feedback",
                "scene_context",
            ):
                return None
            return candidate
        except Exception:
            self.logger.exception("记忆提炼失败")
            return None



    def _llm_judge_memory_action(
        self,
        candidate: dict[str, Any],
        existing: list[dict[str, Any]],
        llm: Any | None,
    ) -> dict[str, Any]:
        """让 LLM 判断新记忆与现有记忆的关系：create / update / merge / ignore。"""
        if not llm or not existing:
            return {"action": "create"}

        existing_text = "\n\n".join(
            f"ID={m['id']}\n类型：{m['memory_type']}\n标题：{m['title']}\n内容：{m['content']}"
            for m in existing
        )
        prompt = (
            "你是记忆治理专家。请判断新记忆与现有记忆的关系。\n\n"
            f"新记忆：\n类型：{candidate['memory_type']}\n标题：{candidate['title']}\n内容：{candidate['content']}\n\n"
            f"现有记忆（按相关性排序）：\n{existing_text}\n\n"
            "判断规则：\n"
            "- 如果新记忆与某条现有记忆内容高度重复：返回 ignore\n"
            "- 如果新记忆是对现有记忆的补充或更新：返回 update，指明 target_id\n"
            "- 如果新记忆和现有记忆可以合并成一条更完整的：返回 merge，指明 target_id 和 merged_content\n"
            "- 如果新记忆是独立的、不重复的：返回 create\n\n"
            '只返回JSON：{"action": "create|update|merge|ignore", "target_id": null, "merged_content": null, "reason": ""}'
        )
        try:
            raw = llm.complete_text(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=500,
            )
            self.logger.info("记忆去重判断原始响应: %s", raw)
            raw = raw.strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[1] if "\n" in raw else ""
            if raw.endswith("```"):
                raw = raw.rsplit("\n", 1)[0] if "\n" in raw else raw[:-3]
            result = json.loads(raw.strip())
            if isinstance(result, dict) and result.get("action") in (
                "create",
                "update",
                "merge",
                "ignore",
            ):
                return result
        except Exception:
            self.logger.exception("记忆去重判断失败，回退到 create")
        return {"action": "create"}

    def _extract_tags_from_content(
        self,
        memory_type: str,
        title: str,
        content: str,
        llm: Any | None,
    ) -> list[str]:
        """基于记忆内容让 LLM 重新提取 tags。"""
        if not llm:
            return []
        prompt = (
            f"你是标签提取专家。请为以下长期记忆提取 3-8 个精准标签，"
            f"用于后续检索和去重。标签应覆盖记忆的核心主题和关键实体。\n\n"
            f"类型：{memory_type}\n"
            f"标题：{title}\n"
            f"内容：{content[:500]}\n\n"
            f"只返回 JSON 字符串数组，如 [\"标签1\", \"标签2\"]。"
        )
        try:
            raw = llm.complete_text(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=150,
            )
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
            if cleaned.endswith("```"):
                cleaned = cleaned.rsplit("\n", 1)[0] if "\n" in cleaned else cleaned[:-3]
            cleaned = cleaned.strip()
            if not cleaned:
                return []
            match = re.search(r"\[.*?\]", cleaned, re.DOTALL)
            if match:
                cleaned = match.group(0)
            tags = json.loads(cleaned)
            if isinstance(tags, list):
                return [str(t).strip() for t in tags if str(t).strip()]
        except Exception:
            self.logger.exception("标签重新提取失败")
        return []


