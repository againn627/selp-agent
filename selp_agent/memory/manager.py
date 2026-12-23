"""记忆管理器：统一处理写入、检索、压缩和上下文构建。"""

from __future__ import annotations

import json
import shutil
import threading
from typing import Any, Callable

import tiktoken

from ..agent.context import build_context
from ..agent.plan import build_plan_context
from ..agent.quotes import render_quotes
from ..timefmt import with_timestamp
from ..llm.vision_image import estimate_image_tokens
from ..config import USER_DATA_DIR, COMPACT_THRESHOLD, KEEP_TOKENS
from ..logging_utils import get_logger
from .file_memory import MemoryFileStore
from .skill_store import SkillFileStore
from .store import MemoryStore
from .live_messages import LiveMessages

# 上下文、工具输出和 Skill 都是普通文本，计数/截断时不解释特殊 token 字面量。
_tiktoken_enc = tiktoken.get_encoding("cl100k_base")


def _is_turn_start(message: dict[str, Any]) -> bool:
    """轮次起点只能是原始用户输入；补充消息虽然也是 role='user'，但属于轮内内容。"""
    return message.get("role") == "user" and message.get("kind", "user") == "user"


# 工具结果持久化阈值：超过此字符数则写入磁盘
MAX_TOOL_RESULT_CHARS = 50_000

# Skill 注入的 token 上限，超过则只注入名称
SKILL_MAX_TOKENS = 2000

# 幂等工具：同参数重复调用时只保留最后一次结果
DEDUP_TOOLS = {
    "read_file",
    "read_skill",
    "read_builtin_doc",
    "list_files",
    # 同参数重搜结果完全相同；一次会话里同一关键词常被反复搜多轮
    "grep_files",
    "glob_files",
    # 同参数重读同一段历史内容完全相同，只保留最后一次
    "read_conversation_turns",
    "history_search",
    "read_call_records",
}

class MemoryManager:
    def __init__(
        self,
        db_path: str | None = None,
        store: MemoryStore | None = None,
        project_id: str = "default",
        project_context: Any | None = None,
        compact_threshold: int = COMPACT_THRESHOLD,
        keep_tokens: int = KEEP_TOKENS,
    ):
        self._owns_store = store is None
        self.store = store or MemoryStore(db_path=db_path)
        self.run_id = None
        self.attempt_no = 1
        self.live = LiveMessages(self)
        self.project_id = project_id
        self.project_context = project_context
        self.compact_threshold = compact_threshold
        self.keep_tokens = keep_tokens
        self.file_store = MemoryFileStore(project_id=project_id, max_chars=2000)
        self.skill_store = SkillFileStore()
        self.logger = get_logger("selp_agent.memory.manager")
        self.tool_registry = None
        # 压缩回调：供上层（SSE / UI）订阅。压缩在当前请求中同步执行。
        self._compact_lock = threading.Lock()
        self.on_compact_start: Callable[[], None] | None = None
        self.on_compact_end: Callable[[], None] | None = None
        self.on_prompt_tokens: Callable[[int], None] | None = None
        self._last_compaction_check = 0

    def _insert_message(self, **kwargs):
        kwargs.setdefault("run_id", self.run_id)
        if kwargs.get("run_id") is None:
            kwargs["run_id"] = self.run_id
        kwargs.setdefault("attempt_no", self.attempt_no)
        return self.store.sessions.add_message(**kwargs)

    def _add_message(self, **kwargs):
        kind = kwargs.get("kind")
        if kind in ("assistant", "thinking"):
            mid = self.live.final(kind, kwargs.get("content", ""))
            if mid is not None:
                return mid
        return self._insert_message(**kwargs)

    def create_session(self, title: str = "默认会话") -> str:
        return self.store.sessions.create_session(project_id=self.project_id, title=title)

    def record_user_message(
        self,
        session_id: str,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        kind: str = "user",
        created_at: float | None = None,
        run_id: str | None = None,
    ) -> int:
        return self._add_message(
            session_id=session_id,
            role="user",
            kind=kind,
            content=content,
            attachments=attachments,
            created_at=created_at,
            run_id=run_id,
        )

    def record_assistant_message(
        self,
        session_id: str,
        content: str,
        llm: Any | None = None,
    ) -> int:
        return self._add_message(
            session_id=session_id,
            role="assistant",
            kind="assistant",
            content=content,
        )

    def record_error_message(self, session_id: str, content: str) -> int:
        """把失败原因落库：会话重载、轮询刷新后仍能在界面上显示。

        kind='error' 的消息不参与模型上下文（build_context 未匹配即跳过），
        也不进摘要，只是这一轮失败的事实记录。
        """
        return self._add_message(
            session_id=session_id,
            role="assistant",
            kind="error",
            content=content,
        )

    def record_thinking(
        self,
        session_id: str,
        content: str,
    ) -> int:
        return self._add_message(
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
        return self._add_message(
            session_id=session_id,
            role="assistant",
            kind="tool_call",
            content="",
            loading=True,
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
        message_id = self._add_message(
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

    def compact_limit(self, llm):
        window = getattr(llm, "context_window", None)
        if not window:
            return self.compact_threshold
        # Keep space for generation and uncertainty in the local token estimate.
        available = window - getattr(llm, "max_tokens", 0)
        if available <= 0:
            raise ValueError("模型输出上限必须小于上下文窗口")
        return min(self.compact_threshold, int(available * 0.95))

    def ensure_fits_window(self, llm, messages, *, tools=True):
        window = getattr(llm, "context_window", None)
        if not window:
            return
        total = self._estimate_prompt_tokens(messages) + (self._tool_schema_tokens() if tools else 0)
        if total + llm.max_tokens > window:
            raise ValueError(f"输入约 {total} tokens，加上预留输出后超过模型窗口 {window}。"
                             "请切换到更大窗口的模型或调低输出上限。")

    def _split_for_compaction(self, rows, keep_tokens):
        """Prefer complete turns. In a long turn keep the latest complete tool batch."""
        start = next((i for i in range(len(rows) - 1, -1, -1) if _is_turn_start(rows[i])), 0)
        kept = 0
        for i in range(len(rows) - 1, -1, -1):
            kept += self._estimate_message_tokens(rows[i])
            if kept > keep_tokens:
                break
        else:
            return 0
        if i < start:
            return next(j for j in range(i + 1, start + 1) if _is_turn_start(rows[j]))

        last_call = next((j for j in range(len(rows) - 1, start, -1)
                          if rows[j]["kind"] == "tool_call"), start)
        cuts = [j for j in range(start + 1, last_call + 1)
                if rows[j - 1]["kind"] == "tool_result" and rows[j]["kind"] != "tool_result"]
        return next((j for j in cuts if j > i), cuts[-1] if cuts else start)

    def _compact_sync(self, session_id, all_messages, llm, system_prompt="", trigger=None) -> bool:
        from ..agent.compaction import run_handoff
        limit = self.compact_limit(llm)
        keep = self.keep_tokens if limit == self.compact_threshold else min(self.keep_tokens, limit // 2)
        split = self._split_for_compaction(all_messages, keep)
        if not split:
            return False
        with self._compact_lock:
            if self.on_compact_start:
                self.on_compact_start()
            try:
                cid = run_handoff(self, session_id, all_messages, split, llm,
                                  getattr(self, "cancelled", {}), trigger)
                if cid:
                    try:
                        after = self.estimate_context_tokens(session_id, system_prompt)
                        self.store.compactions.record_after_tokens(cid, after)
                    except Exception:
                        self.logger.exception("交接已完成，记录压缩后用量失败")
                return bool(cid)
            finally:
                if self.on_compact_end:
                    self.on_compact_end()

    def check_and_compact_sync(self, session_id, llm, recent_dialogue=None,
                               system_prompt="", messages=None) -> bool:
        if not llm:
            return False
        if messages is None:
            messages = self._compose_context(session_id, system_prompt, recent_dialogue)
        total = self._estimate_prompt_tokens(messages) + self._tool_schema_tokens()
        actual = getattr(self, "last_prompt_tokens", 0)
        if not getattr(self, "parent_session_id", ""):
            actual = max(actual, self.store.sessions.get_prompt_tokens(session_id))
        if max(total, actual) < self.compact_limit(llm):
            return False
        if recent_dialogue is None:
            recent_dialogue = self._recent_context_rows(session_id)
        if not recent_dialogue or recent_dialogue[-1]["id"] == self._last_compaction_check:
            return False
        done = self._compact_sync(session_id, recent_dialogue, llm, system_prompt,
                                  trigger={"estimated": total, "actual": actual})
        self._last_compaction_check = recent_dialogue[-1]["id"]
        if done:
            self.last_prompt_tokens = 0
        return done

    @classmethod
    def _estimate_prompt_tokens(cls, messages: list[dict[str, Any]]) -> int:
        """估算已经组装好的模型消息，文本和图片使用统一口径。

        只累加模型真正会读到的文本内容：各 role 的正文、工具调用的函数名与参数。
        不再把整条消息 json.dumps 后计数——那样会把 role / tool_call_id / 引号 /
        花括号等 JSON 结构外壳也算进去，长会话里可虚高 14% 以上，导致过早压缩。
        图片按最终尺寸单独估算，不把 base64 当成文本。
        """
        total = 0
        for message in messages:
            content = message.get("content", "")
            if isinstance(content, list):
                # 图片与原附件使用相同的尺寸预算和估算函数。
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") == "image_url":
                        total += estimate_image_tokens(part.get("image_url", {}).get("url", ""))
                    else:
                        text = part.get("text")
                        if isinstance(text, str):
                            total += len(_tiktoken_enc.encode_ordinary(text))
            elif isinstance(content, str):
                total += len(_tiktoken_enc.encode_ordinary(content))
            # 工具调用的函数名与参数是真实发给模型的内容，需计入。
            for tool_call in message.get("tool_calls") or []:
                function = tool_call.get("function", {}) if isinstance(tool_call, dict) else {}
                if not isinstance(function, dict):
                    continue
                name = function.get("name", "")
                arguments = function.get("arguments", "")
                if isinstance(name, str):
                    total += len(_tiktoken_enc.encode_ordinary(name))
                if isinstance(arguments, str):
                    total += len(_tiktoken_enc.encode_ordinary(arguments))
        return total

    def _active_context(self, session_id):
        return self.store.compactions.get_latest_summary(session_id)

    def _recent_context_rows(self, session_id):
        active = self._active_context(session_id)
        boundary = active["source_until_message_id"] if active else 0
        sub = bool(getattr(self, "parent_session_id", ""))
        source = self if sub else self.store.sessions
        rows = source.get_messages_since(session_id, after_message_id=boundary)
        if boundary and rows and not _is_turn_start(rows[0]):
            # An intra-turn cut must replay the user's actual input and all supplements.
            table, owner = ("sub_messages", "sub_session_id") if sub else ("messages", "session_id")
            pinned = self.store.fetchall(f"""SELECT * FROM {table}
                WHERE {owner}=? AND kind IN ('user','supplement') AND id BETWEEN
                (SELECT MAX(id) FROM {table} WHERE {owner}=? AND kind='user' AND id<=?) AND ?
                ORDER BY id""", (session_id, session_id, boundary, boundary))
            rows = [source._row_to_message(row) for row in pinned] + rows
        return rows

    def _historical_users(self, session_id: str, until: int) -> list[dict]:
        """Read original user text once per checkpoint, newest first. Never replay tool output."""
        sub = bool(getattr(self, "parent_session_id", ""))
        table, owner = ("sub_messages", "sub_session_id") if sub else ("messages", "session_id")
        source = self if sub else self.store.sessions
        rows = self.store.fetchall(f"""SELECT * FROM {table} WHERE {owner}=? AND id<=?
            AND kind IN ('user','supplement') ORDER BY id DESC""", (session_id, until))
        encode = _tiktoken_enc.encode_ordinary
        remaining = 20_000
        users = []
        for raw in rows:
            row = source._row_to_message(raw)
            content = render_quotes(row["content"], row.get("quotes"), [])
            if row["kind"] == "supplement":
                content = "【补充】" + content
            content = with_timestamp(content, row["created_at"])
            for part in row["attachments"]:
                content += "\n附件：" + str(part.get("path", ""))
            tokens = encode(content)
            if len(tokens) > 4000:
                head = _tiktoken_enc.decode(tokens[:1980], errors="ignore")
                tail = _tiktoken_enc.decode(tokens[-1980:], errors="ignore")
                content = f"{head}…（省略{len(content) - len(head) - len(tail)}个字符）…{tail}"
            size = len(encode(f"[id={row['id']}] {content}\n"))
            if size > remaining:
                break
            users.append({"id": row["id"], "content": content})
            remaining -= size
        return users[::-1]

    def _runtime_state(self, session_id):
        from ..tools.shell import shared_background_processes
        parts = []
        plan = build_plan_context(self.store.plans.get_current_plan(session_id))
        if plan:
            parts.append(plan)
        processes = shared_background_processes.running_for(session_id)
        if processes:
            parts.append("运行中的后台进程：" + json.dumps(processes, ensure_ascii=False))
        agents = self.store.fetchall("""SELECT id,agent_type,title FROM sub_sessions
            WHERE parent_session_id=? AND status='running'""", (session_id,))
        if agents:
            parts.append("运行中的子 Agent：" + json.dumps([dict(r) for r in agents], ensure_ascii=False))
        return "\n".join(parts)

    def _compose_context(self, session_id, system_prompt, recent=None, user_input=""):
        active = self._active_context(session_id)
        skills = self.skill_store.list_enabled()
        text = "\n".join(f"- {item['name']}：{item['description']}" for item in skills)
        if len(_tiktoken_enc.encode_ordinary(text)) > SKILL_MAX_TOKENS:
            skills = [{"name": item["name"], "description": ""} for item in skills]
        return build_context(
            system_prompt=system_prompt, user_input=user_input,
            session_summary=active["summary_text"] if active else "",
            historical_users=active["user_messages"] if active else [],
            runtime_state=self._runtime_state(session_id),
            user_instructions=self.file_store.read_instructions(),
            global_memory=self.file_store.read("global"), project_memory=self.file_store.read("project"),
            skills=skills, recent_messages=self._clear_old_tool_results(
                self._recent_context_rows(session_id) if recent is None else recent))

    def estimate_context_tokens(self, session_id, system_prompt, llm=None, user_input=""):
        messages = self._compose_context(session_id, system_prompt, user_input=user_input)
        return self._estimate_prompt_tokens(messages) + self._tool_schema_tokens()

    def _tool_schema_tokens(self):
        return len(_tiktoken_enc.encode_ordinary(json.dumps(self.tool_registry.as_openai_schemas(), ensure_ascii=False))) if self.tool_registry else 0

    def estimate_context_breakdown(self, session_id, system_prompt, user_input=""):
        messages = self._compose_context(session_id, system_prompt, user_input=user_input)
        return {"system_prompt_tokens": self._estimate_prompt_tokens([m for m in messages if m["role"] == "system"]),
                "history_tokens": self._estimate_prompt_tokens([m for m in messages if m["role"] != "system"]),
                "tools_tokens": self._tool_schema_tokens(), "input_user_tokens": 0}

    def build_prompt_messages(self, session_id, system_prompt, user_input, llm):
        recent = self._recent_context_rows(session_id)
        extra = user_input if getattr(self, "parent_session_id", "") else ""
        messages = self._compose_context(session_id, system_prompt, recent, user_input=extra)
        if self.check_and_compact_sync(session_id, llm, recent, system_prompt, messages):
            return self._compose_context(session_id, system_prompt, user_input=extra)
        return messages

    @staticmethod
    def _estimate_message_tokens(msg: dict[str, Any]) -> int:
        # thinking 不会注入后续模型上下文，也不应触发历史压缩。
        if msg.get("kind") == "thinking":
            return 0
        # 失败原因（kind='error'）只用于界面展示，同样不进上下文。
        if msg.get("kind") == "error":
            return 0
        # tool_call 的正文是空的，实际发给模型的是 tool_args_json。
        if msg.get("kind") == "tool_call":
            content = json.dumps(msg.get("tool_args", {}), ensure_ascii=False)
        else:
            content = msg.get("content", "") or ""
        tokens = max(1, len(_tiktoken_enc.encode_ordinary(content)))
        # 图片挂在 attachments 上，正文只有一句“已读取图片：…”，只看正文会把整张图的
        # 视觉成本算成 0（build_context 渲染后的路径由 _estimate_prompt_tokens 记账）。
        return tokens + sum(
            estimate_image_tokens(part.get("path", ""))
            for part in (msg.get("attachments") or [])
            if isinstance(part, dict) and part.get("type") == "image"
        )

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
        self.last_prompt_tokens = tokens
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
        return deleted
