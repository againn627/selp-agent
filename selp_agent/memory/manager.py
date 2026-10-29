"""记忆管理器：统一处理写入、检索、压缩和上下文构建。"""

from __future__ import annotations

import json
import shutil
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
from .tool_names import MEMORY_TOOLS

_tiktoken_enc = tiktoken.get_encoding("cl100k_base")


def _is_turn_start(message: dict[str, Any]) -> bool:
    """轮次起点只能是原始用户输入；补充消息虽然也是 role='user'，但属于轮内内容。"""
    return message.get("role") == "user" and message.get("kind", "user") == "user"


# 工具结果持久化阈值：超过此字符数则写入磁盘
MAX_TOOL_RESULT_CHARS = 50_000

# Skill 注入的 token 上限，超过则只注入名称
SKILL_MAX_TOKENS = 2000

# DeepSeek Vision 文档中的单图 token 量处于 300 左右；本地无法获知厂商的精确计费结果，
# 取 500 作为跨模型的保守近似值，避免把图片 base64 当成文本 token 计算。
IMAGE_TOKEN_ESTIMATE = 500

# 幂等工具：同参数重复调用时只保留最后一次结果
DEDUP_TOOLS = {
    "read_file",
    "read_skill",
    "list_files",
    # 同参数重读同一段历史内容完全相同，只保留最后一次
    "read_conversation_turns",
    "history_search",
    "read_tool_result",
}

# 会话摘要只复述对话正文。工具调用参数和工具输出属于过程痕迹，原文仍完整保存在
# messages 表里，需要细节时用 history_search / read_conversation_turns /
# read_tool_result 检索，不必让摘要承载。
SUMMARY_RULES = """\
材料范围：
- 只依据下面给出的对话正文（用户消息和助手回复），不要引入记忆内容、系统配置或工具输出；
- 用户消息与助手回复严格区分，不得把助手自己的做法写成用户要求。

归属规则：
- “用户明确要求”只写用户自己说出或确认的内容，尽量保留原话和关键数字；
- 助手自行决定的处理方式（工具选型、目录、参数、格式、阈值等）不是用户要求，最多在“处理方式”里写“助手选择……”，没有重要信息就整条省略；
- 环境事实（操作系统、路径、代理端口、运行时等）写进“关键文件与配置”并以“环境：”开头，不要写成“需…”“必须…”。

内容要求：
1) 按“任务目标、用户明确要求、已完成、进行中、待办、处理方式、关键文件与配置、错误与失败原因”组织，没有内容的条目直接省略；
2) 保留用户的主要意图和关键决策，保留助手已经给出的结论、结果和未完成事项；
3) 保留关键文件路径、命令、配置名和关键数字，但不要抄写工具调用参数或工具输出正文；
4) 去除重复、啰嗦或已确认的内容，无意义的内容不记录；
5) 不得猜测或添加给定文本中不存在的信息；
6) 摘要正文最多12000字（含标点），超出时优先删除重复和次要细节；不要添加格式标记。
"""


class MemoryManager:
    def __init__(
        self,
        db_path: str | None = None,
        store: MemoryStore | None = None,
        project_id: str = "default",
        project_context: Any | None = None,
        compact_threshold: int = COMPACT_THRESHOLD,
        keep_tokens: int = KEEP_TOKENS,
        automatic_memory: bool = False,
        events: Any | None = None,
    ):
        self._owns_store = store is None
        self.store = store or MemoryStore(db_path=db_path)
        self.project_id = project_id
        self.project_context = project_context
        self.compact_threshold = compact_threshold
        self.keep_tokens = keep_tokens
        self.automatic_memory = automatic_memory
        self.events = events
        self.file_store = MemoryFileStore(project_id=project_id, max_chars=2000)
        self.skill_store = SkillFileStore()
        self.logger = get_logger("selp_agent.memory.manager")
        self.tool_registry = None
        # 压缩回调：供上层（SSE / UI）订阅。压缩在当前请求中同步执行。
        self._compact_lock = threading.Lock()
        self.on_compact_start: Callable[[], None] | None = None
        self.on_compact_end: Callable[[], None] | None = None
        self.on_prompt_tokens: Callable[[int], None] | None = None
        self.on_compact_saved: Callable[[str, int, dict[str, Any] | None], None] | None = None

    def create_session(self, title: str = "默认会话") -> str:
        return self.store.sessions.create_session(project_id=self.project_id, title=title)

    def record_user_message(
        self,
        session_id: str,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        kind: str = "user",
        created_at: float | None = None,
    ) -> int:
        return self.store.sessions.add_message(
            session_id=session_id,
            role="user",
            kind=kind,
            content=content,
            attachments=attachments,
            created_at=created_at,
        )

    def record_assistant_message(
        self,
        session_id: str,
        content: str,
        llm: Any | None = None,
        event_ids: list[str] | None = None,
    ) -> int:
        return self.store.sessions.add_message(
            session_id=session_id,
            role="assistant",
            kind="assistant",
            content=content,
            event_ids=event_ids,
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
        # 参数只存 tool_args_json；正文留空，避免与参数 JSON 重复存一份。
        return self.store.sessions.add_message(
            session_id=session_id,
            role="assistant",
            kind="tool_call",
            content="",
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
            "工具结果超过 50000 字符，完整内容已保存到文件。\n\n"
            "【结果预览】\n"
            f"{preview}\n\n"
            "【完整文件】\n"
            f"{filepath}\n"
            f"共 {len(result)} 字符。若需要完整结果，请调用 read_file，"
            "并通过 lines 和 offset 分段读取；不要假设预览内容代表完整结果。"
        )

    def record_tool_result(
        self,
        session_id: str,
        name: str,
        result: str,
        llm: Any | None = None,
        tool_call_id: str | None = None,
        sub_session_id: str | None = None,
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
    ) -> int:
        content = self.format_large_tool_result(session_id, tool_call_id, result)
        message_id = self.store.sessions.add_message(
            session_id=session_id,
            role="tool",
            kind="tool_result",
            content=content,
            tool_name=name,
            tool_call_id=tool_call_id,
            sub_session_id=sub_session_id,
            code=code,
            attachments=attachments,
        )
        return message_id

    def _compact_sync(
        self,
        session_id: str,
        all_messages: list[dict[str, Any]],
        llm: Any,
    ) -> bool:
        """同步压缩历史，完成后才允许当前请求继续。"""
        keep_target = self.keep_tokens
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

        # 将近似 token 切分点对齐到下一轮 user 消息。这样摘要以完整的
        # 助手轮次结束，压缩后保留的上下文始终从 user 消息开始。
        # 补充消息（kind='supplement'）也是 role='user'，但属于轮内内容，
        # 不能当成轮次起点，否则会把原始输入和补充切开。
        while split_idx < len(all_messages) and not _is_turn_start(all_messages[split_idx]):
            split_idx += 1
        while split_idx > 0 and _is_turn_start(all_messages[split_idx - 1]):
            split_idx -= 1

        if split_idx <= 0 or split_idx >= len(all_messages):
            return False
        candidates = all_messages[:split_idx]

        with self._compact_lock:
            self.logger.info(
                "启动同步压缩: session_id=%s candidate_messages=%s",
                session_id,
                len(candidates),
            )
            if self.on_compact_start:
                try:
                    self.on_compact_start()
                except Exception:
                    self.logger.exception("on_compact_start 回调异常")
            try:
                old_summary_row = self.store.summaries.get_latest_summary(session_id)
                existing_summary = old_summary_row["summary_text"] if old_summary_row else ""
                summary_text = self._summarize_messages(
                    candidates, llm=llm, existing_summary=existing_summary
                )
                source_until_message_id = candidates[-1]["id"]
                self.store.summaries.replace_summary(
                    session_id=session_id,
                    summary_text=summary_text,
                    open_tasks=None,
                    source_until_message_id=source_until_message_id,
                )
                if self.on_compact_saved:
                    try:
                        self.on_compact_saved(session_id, source_until_message_id, old_summary_row)
                    except Exception:
                        self.logger.exception("提交记忆提取任务失败")
                self.logger.info(
                    "同步压缩完成: session_id=%s compacted_messages=%s source_until=%s",
                    session_id,
                    len(candidates),
                    source_until_message_id,
                )
                return True
            except Exception as exc:
                self.logger.exception("同步压缩失败")
                raise RuntimeError("上下文压缩失败，请稍后重试") from exc
            finally:
                if self.on_compact_end:
                    try:
                        self.on_compact_end()
                    except Exception:
                        self.logger.exception("on_compact_end 回调异常")

    def check_and_compact_sync(
        self,
        session_id: str,
        llm: Any,
        recent_dialogue: list[dict[str, Any]] | None = None,
        system_prompt: str = "",
        user_input: str = "",
    ) -> bool:
        """检查上下文大小，超过阈值时同步压缩并返回是否已压缩。"""
        if not llm:
            return False

        if recent_dialogue is None:
            latest_summary = self.store.summaries.get_latest_summary(session_id)
            after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0

            recent_dialogue = self.store.sessions.get_messages_since(
                session_id=session_id,
                after_message_id=after_message_id,
            )
            recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        total_tokens = (
            self.estimate_context_tokens(session_id, system_prompt, llm, user_input=user_input)
            if system_prompt
            else sum(self._estimate_message_tokens(m) for m in recent_dialogue)
        )
        if total_tokens > self.compact_threshold:
            compacted = self._compact_sync(session_id, recent_dialogue, llm)
            self.logger.info(
                "触发同步压缩: session_id=%s total_tokens=%s threshold=%s compacted=%s",
                session_id,
                total_tokens,
                self.compact_threshold,
                compacted,
            )
            return compacted
        return False

    @classmethod
    def _estimate_prompt_tokens(cls, messages: list[dict[str, Any]]) -> int:
        """估算已经组装好的模型消息，文本和图片使用统一口径。"""
        total = 0
        image_count = 0
        for message in messages:
            normalized = dict(message)
            content = normalized.get("content", "")
            if isinstance(content, list):
                parts: list[dict[str, Any]] = []
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") == "image_url":
                        image_count += 1
                        parts.append({"type": "image_url", "image_url": "[image]"})
                    else:
                        parts.append(part)
                normalized["content"] = parts
            total += len(_tiktoken_enc.encode(json.dumps(normalized, ensure_ascii=False)))
        return total + image_count * IMAGE_TOKEN_ESTIMATE

    def estimate_context_tokens(
        self,
        session_id: str,
        system_prompt: str,
        llm: Any,
        user_input: str = "",
    ) -> int:
        """估算下一次请求的上下文 token 数，不触发压缩或修改状态。"""
        latest_summary = self.store.summaries.get_latest_summary(session_id)
        after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0
        recent_dialogue = self.store.sessions.get_messages_since(
            session_id=session_id,
            after_message_id=after_message_id,
        )
        recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        skills = self.skill_store.list_enabled()
        skill_text = "\n".join(f"- {s['name']}：{s['description']}" for s in skills)
        if len(_tiktoken_enc.encode(skill_text)) > SKILL_MAX_TOKENS:
            skills = [{"name": s["name"], "description": ""} for s in skills]

        messages = build_context(
            system_prompt=system_prompt,
            user_input=user_input,
            session_summary=latest_summary["summary_text"] if latest_summary else "",
            summary_scope_end=latest_summary["source_until_message_id"] if latest_summary else 0,
            global_memory=self.file_store.read("global"),
            project_memory=self.file_store.read("project"),
            skills=skills,
            recent_messages=recent_dialogue,
        )
        total = self._estimate_prompt_tokens(messages)
        if self.tool_registry is not None:
            total += len(_tiktoken_enc.encode(json.dumps(
                self.tool_registry.as_openai_schemas(), ensure_ascii=False,
            )))
        return total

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
        summary_scope_end = latest_summary["source_until_message_id"] if latest_summary else 0

        # 取所有消息（包括 tool_call/tool_result/thinking）
        recent_dialogue = self.store.sessions.get_messages_since(
            session_id=session_id,
            after_message_id=after_message_id,
        )

        # Layer 2: 清除非最近轮次的 compactable 工具结果内容
        recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        # 检查并同步压缩；压缩完成后重新加载摘要和剩余对话再发给模型。
        if self.check_and_compact_sync(
            session_id,
            llm,
            recent_dialogue=recent_dialogue,
            system_prompt=system_prompt,
        ):
            latest_summary = self.store.summaries.get_latest_summary(session_id)
            after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0
            combined_summary_text = latest_summary["summary_text"] if latest_summary else ""
            summary_scope_end = latest_summary["source_until_message_id"] if latest_summary else 0
            recent_dialogue = self.store.sessions.get_messages_since(
                session_id=session_id,
                after_message_id=after_message_id,
            )
            recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        # 读取文件化长期记忆
        global_memory = self.file_store.read("global")
        project_memory = self.file_store.read("project")

        # 注入已启用的 Skill，按 token 长度降级
        skills = self.skill_store.list_enabled()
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
            summary_scope_end=summary_scope_end,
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
        # thinking 不会注入后续模型上下文，也不应触发历史压缩。
        if msg.get("kind") == "thinking":
            return 0
        # tool_call 的正文是空的，实际发给模型的是 tool_args_json。
        if msg.get("kind") == "tool_call":
            content = json.dumps(msg.get("tool_args", {}), ensure_ascii=False)
        else:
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
        if self._owns_store:
            self.store.close()

    def set_tool_registry(self, tool_registry) -> None:
        self.tool_registry = tool_registry

    def record_prompt_tokens(self, tokens: int) -> None:
        """记录模型返回的实际 prompt token 数，供 UI 优先展示。"""
        if tokens > 0 and self.on_prompt_tokens:
            try:
                self.on_prompt_tokens(tokens)
            except Exception:
                self.logger.exception("记录模型 prompt token 失败")

    def list_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.store.sessions.list_sessions(limit=limit, project_id=self.project_id)

    def list_skills(self) -> list[dict[str, Any]]:
        return self.skill_store.list_all()

    def set_skill_enabled(self, name: str, enabled: bool) -> bool:
        return self.skill_store.set_enabled(name, enabled)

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
        deleted = self.store.sessions.delete_session(session_id)
        if deleted and self.events:
            self.events.remove_session_sources(session_id)
        return deleted

    @staticmethod
    def _summary_dialogue(
        messages: list[dict[str, Any]],
    ) -> str:
        """把待压缩区间还原成纯对话正文，供摘要使用。

        只保留用户消息和助手回复的正文及附件路径；thinking 是推理过程，
        tool_call / tool_result 是过程痕迹，memory 类工具更与会话无关，
        它们都不进入摘要（原文仍在 messages 表中可检索）。
        """
        lines: list[str] = []
        for m in messages:
            kind = m.get("kind")
            if kind in {"tool_call", "tool_result"} and m.get("tool_name") in MEMORY_TOOLS:
                # 记忆是独立存储、每次请求单独注入，不属于会话内容；这层判断在
                # 将来恢复“工具摘要”时仍要保证记忆工具整类跳过。
                continue
            if kind not in {"user", "supplement", "assistant"}:
                # 其余工具参数、工具输出和 thinking 都是过程痕迹，原文仍可检索。
                continue
            content = (m.get("content") or "").strip()
            parts = [
                part for part in (m.get("attachments") or [])
                if isinstance(part, dict) and part.get("path")
            ]
            if not content and not parts:
                continue
            prefix = "用户（补充）" if kind == "supplement" else ("用户" if m.get("role") == "user" else "助手")
            lines.append(f"{prefix}: {content}" if content else f"{prefix}:（仅附件）")
            for part in parts:
                lines.append(f"附件引用（{part.get('type', 'file')}）：{part['path']}")
        return "\n\n".join(lines)

    def _summarize_messages(
        self,
        messages: list[dict[str, Any]],
        llm: Any,
        existing_summary: str = "",
    ) -> str:
        dialogue_text = self._summary_dialogue(messages)
        if not dialogue_text:
            # 该区间只有工具调用、记忆查询或思考，没有可复述的对话正文。
            # 有旧摘要就沿用；没有则写一条明说“无正文”的占位，避免边界推进后
            # 该段上下文彻底消失（原文仍可用检索工具取回）。
            self.logger.info("压缩区间没有对话正文: has_existing=%s", bool(existing_summary))
            if existing_summary and existing_summary.strip():
                return existing_summary.strip()
            return (
                "（本段历史只有工具调用、记忆查询和推理过程，没有用户提问或助手答复正文；"
                "需要细节时用 history_search、read_conversation_turns 和 read_tool_result 检索原文。）"
            )

        if existing_summary and existing_summary.strip():
            merge_hint = (
                "你是一位对话摘要专家。以下分为两部分：\n"
                "【第一部分】是之前已经压缩好的历史总摘要；\n"
                "【第二部分】是从上次压缩结束后到现在的新对话正文。\n"
                "请将两部分合并，生成一份信息完整、时序连续的新总摘要。\n\n"
                f"{SUMMARY_RULES}"
                "合并规则：\n"
                "- 旧摘要里来源不明、明显来自工具输出或环境约定的内容，按上面的归属规则改写为环境事实或删除；\n"
                "- 如果新对话与旧摘要冲突，以新对话中明确出现的信息为准。\n\n"
                f"【第一部分：旧总摘要】\n{existing_summary.strip()}\n\n"
                f"【第二部分：新对话】\n{dialogue_text}"
            )
            prompt_content = f"请合并生成新的总摘要：\n\n{merge_hint}"
        else:
            prompt_content = (
                "你是一位对话摘要专家。请将以下对话历史总结成一份信息完整的摘要。\n\n"
                f"{SUMMARY_RULES}"
                f"\n请总结以下对话：\n\n{dialogue_text}"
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
        )
        self.logger.info("LLM 生成会话摘要: length=%s", len(summary))
        cleaned = (summary or "").strip()
        if not cleaned:
            # 模型返回空正文时不能把空摘要写库，否则摘要注入直接失效、旧摘要也丢了。
            self.logger.warning("摘要模型返回空正文，沿用原摘要")
            return (existing_summary or "").strip() or (
                "（本段历史的摘要生成失败，仅有工具调用和推理过程；需要细节时用 history_search、"
                "read_conversation_turns 和 read_tool_result 检索原文。）"
            )
        # 只存正文；展示时的【当前会话摘要】标题与检索提示由 build_context 统一添加。
        return cleaned
