"""子 Agent 的独立会话和消息存储。"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from ..agent.context import build_context
from ..logging_utils import get_logger


class SubMemory:
    """使用 sub_sessions/sub_messages，避免子 Agent 污染主会话列表。"""

    def __init__(self, store, project_context=None):
        self.store = store
        self.project_context = project_context
        self.logger = get_logger("selp_agent.memory.sub_manager")
        self.on_compact_start = None
        self.on_compact_end = None

    def create_session(self, parent_session_id: str, agent_type: str, title: str = "") -> str:
        session_id = str(uuid.uuid4())
        now = time.time()
        title = title or f"subagent-{agent_type}-{session_id[:8]}"
        self.store.execute(
            """
            INSERT INTO sub_sessions
                (id, parent_session_id, agent_type, title, status, input_file, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, parent_session_id, agent_type, title, "running", "", now, now),
        )
        return session_id

    def update_status(self, session_id: str, status: str) -> None:
        self.store.execute(
            "UPDATE sub_sessions SET status = ?, updated_at = ? WHERE id = ?",
            (status, time.time(), session_id),
        )

    def record_user_message(self, session_id: str, content: str) -> int:
        return self._add_message(session_id, "user", "user", content)

    def record_assistant_message(self, session_id: str, content: str, llm: Any | None = None) -> int:
        return self._add_message(session_id, "assistant", "assistant", content)

    def record_thinking(self, session_id: str, content: str) -> int:
        return self._add_message(session_id, "assistant", "thinking", content)

    def record_tool_call(
        self,
        session_id: str,
        name: str,
        args: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> int:
        content = f"调用工具 {name}({json.dumps(args, ensure_ascii=False)[:1000]})"
        return self._add_message(
            session_id, "assistant", "tool_call", content,
            tool_name=name, tool_args=args, tool_call_id=tool_call_id,
        )

    def record_tool_result(
        self,
        session_id: str,
        name: str,
        result: str,
        llm: Any | None = None,
        tool_call_id: str | None = None,
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
    ) -> int:
        content = self.format_large_tool_result(session_id, tool_call_id, result)
        return self._add_message(
            session_id, "tool", "tool_result", content,
            tool_name=name, tool_call_id=tool_call_id,
            code=code, attachments=attachments,
        )

    def format_large_tool_result(self, session_id: str, tool_call_id: str | None, result: str) -> str:
        max_chars = 12_000
        if len(result) <= max_chars:
            return result
        self.logger.info(
            "子 Agent 工具结果已截断: session_id=%s tool_call_id=%s chars=%s",
            session_id, tool_call_id, len(result),
        )
        return (
            f"工具结果过长（共 {len(result)} 字符），仅显示前 10000 字符。"
            "请缩小路径或搜索模式后重试，不要根据截断结果推断完整文件列表。\n\n"
            + result[:10_000]
        )

    def get_session_info(self, session_id: str) -> dict[str, str]:
        row = self.store.fetchone("SELECT status, agent_type FROM sub_sessions WHERE id = ?", (session_id,))
        return {"status": str(row["status"]), "agent_type": str(row["agent_type"])} if row else {"status": "error", "agent_type": ""}

    def build_prompt_messages(
        self,
        session_id: str,
        system_prompt: str,
        user_input: str = "",
        llm: Any | None = None,
    ) -> list[dict[str, Any]]:
        recent = self.get_messages_since(session_id)
        if user_input:
            recent.append({"role": "user", "kind": "user", "content": user_input})
        return build_context(system_prompt=system_prompt, user_input="", recent_messages=recent)

    def get_messages_since(self, session_id: str, after_message_id: int = 0) -> list[dict[str, Any]]:
        rows = self.store.fetchall(
            """
            SELECT id, role, kind, content, code, attachments, tool_name, tool_args_json, tool_call_id, created_at
            FROM sub_messages
            WHERE sub_session_id = ? AND id > ?
            ORDER BY id ASC
            """,
            (session_id, after_message_id),
        )
        return [self._row_to_message(row) for row in rows]

    def _add_message(
        self,
        session_id: str,
        role: str,
        kind: str,
        content: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
        tool_call_id: str | None = None,
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
    ) -> int:
        now = time.time()
        cursor = self.store.execute(
            """
            INSERT INTO sub_messages
                (sub_session_id, role, kind, content, code, attachments, tool_name, tool_args_json, tool_call_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id, role, kind, content, code,
                json.dumps(attachments or [], ensure_ascii=False),
                tool_name, json.dumps(tool_args or {}, ensure_ascii=False), tool_call_id or "", now,
            ),
        )
        self.store.execute(
            "UPDATE sub_sessions SET updated_at = ? WHERE id = ?",
            (now, session_id),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _row_to_message(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "role": row["role"],
            "kind": row["kind"],
            "content": row["content"] or "",
            "code": row["code"],
            "attachments": json.loads(row["attachments"] or "[]"),
            "tool_name": row["tool_name"],
            "tool_args": json.loads(row["tool_args_json"] or "{}"),
            "tool_call_id": row["tool_call_id"],
            "created_at": row["created_at"],
        }
