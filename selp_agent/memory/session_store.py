"""会话消息存储。"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any


class SessionStore:
    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("session")

    def create_session(self, title: str = "默认会话") -> str:
        session_id = str(uuid.uuid4())
        now = time.time()
        self.db.execute(
            """
            INSERT INTO sessions (id, title, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (session_id, title, now, now),
        )
        self.logger.info("创建会话: session_id=%s title=%s", session_id, title)
        return session_id

    def touch_session(self, session_id: str) -> None:
        self.db.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (time.time(), session_id),
        )

    def add_message(
        self,
        session_id: str,
        role: str,
        kind: str,
        content: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
        tool_call_id: str | None = None,
    ) -> int:
        now = time.time()
        payload = json.dumps(tool_args or {}, ensure_ascii=False)
        cursor = self.db.execute(
            """
            INSERT INTO messages (
                session_id, role, kind, content, tool_name, tool_args_json, tool_call_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, role, kind, content, tool_name, payload, tool_call_id, now),
        )
        self.touch_session(session_id)
        message_id = int(cursor.lastrowid)
        self.logger.info(
            "写入消息: session_id=%s message_id=%s role=%s kind=%s tool=%s",
            session_id,
            message_id,
            role,
            kind,
            tool_name or "-",
        )
        return message_id

    def count_messages(self, session_id: str) -> int:
        row = self.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM messages WHERE session_id = ?",
            (session_id,),
        )
        return int(row["cnt"]) if row else 0

    def get_recent_dialogue(
        self,
        session_id: str,
        limit: int = 12,
        after_message_id: int = 0,
    ) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id, role, kind, content, tool_name, tool_args_json, tool_call_id, created_at
            FROM messages
            WHERE session_id = ?
              AND id > ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (session_id, after_message_id, limit),
        )
        return [self._row_to_message(row) for row in reversed(rows)]

    def get_recent_messages(self, session_id: str, limit: int = 30) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id, role, kind, content, tool_name, tool_args_json, tool_call_id, created_at
            FROM messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (session_id, limit),
        )
        return [self._row_to_message(row) for row in reversed(rows)]

    def get_messages_for_compaction(
        self,
        session_id: str,
        after_message_id: int = 0,
        reserve_recent: int = 8,
    ) -> list[dict[str, Any]]:
        all_rows = self.db.fetchall(
            """
            SELECT id, role, kind, content, tool_name, tool_args_json, tool_call_id, created_at
            FROM messages
            WHERE session_id = ? AND id > ?
            ORDER BY id ASC
            """,
            (session_id, after_message_id),
        )
        # 只保留 user/assistant 轮次用于判断 reserve_recent
        dialogue_rows = [r for r in all_rows if r["kind"] in ("user", "assistant")]
        if len(dialogue_rows) <= reserve_recent:
            return []
        # 确定保留的 user/assistant 消息的最小 id
        keep_id = dialogue_rows[-reserve_recent]["id"]
        compact_rows = [r for r in all_rows if r["id"] < keep_id]
        # 确保截取的是完整对话轮次：最后一条不能是 user
        while compact_rows and compact_rows[-1]["role"] == "user":
            compact_rows = compact_rows[:-1]
        return [self._row_to_message(row) for row in compact_rows]

    def update_title(self, session_id: str, title: str) -> None:
        self.db.execute(
            "UPDATE sessions SET title = ? WHERE id = ?",
            (title, session_id),
        )
        self.logger.info("更新会话标题: session_id=%s title=%s", session_id, title)

    def get_last_session(self) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, title, created_at, updated_at
            FROM sessions
            ORDER BY updated_at DESC
            LIMIT 1
            """,
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def delete_messages_after(self, session_id: str, after_message_id: int) -> int:
        """删除指定消息 ID 之后的所有消息，返回删除条数。"""
        cursor = self.db.execute(
            "DELETE FROM messages WHERE session_id = ? AND id > ?",
            (session_id, after_message_id),
        )
        deleted = cursor.rowcount
        if deleted:
            self.logger.info(
                "删除消息: session_id=%s after_message_id=%s deleted=%s",
                session_id, after_message_id, deleted,
            )
        return deleted

    def delete_session(self, session_id: str) -> bool:
        self.db.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.logger.info("删除会话: session_id=%s", session_id)
        return True

    def get_memory_scanned_until(self, session_id: str) -> int:
        row = self.db.fetchone(
            "SELECT memory_scanned_until_message_id FROM sessions WHERE id = ?",
            (session_id,),
        )
        return int(row["memory_scanned_until_message_id"]) if row else 0

    def update_memory_scanned_until(self, session_id: str, message_id: int) -> None:
        self.db.execute(
            "UPDATE sessions SET memory_scanned_until_message_id = ? WHERE id = ?",
            (message_id, session_id),
        )

    def delete_messages_after(self, session_id: str, message_id: int) -> None:
        """删除指定 message_id 之后的所有消息。"""
        self.db.execute(
            "DELETE FROM messages WHERE session_id = ? AND id > ?",
            (session_id, message_id),
        )
        self.logger.info(
            "回滚删除消息: session_id=%s after_message_id=%s",
            session_id,
            message_id,
        )

    def get_messages_since(
        self,
        session_id: str,
        after_message_id: int = 0,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, role, kind, content, tool_name, tool_args_json, tool_call_id, created_at
            FROM messages
            WHERE session_id = ? AND id > ?
            ORDER BY id ASC
        """
        params: tuple[Any, ...] = (session_id, after_message_id)
        if limit:
            sql += " LIMIT ?"
            params = (session_id, after_message_id, limit)
        rows = self.db.fetchall(sql, params)
        return [self._row_to_message(row) for row in rows]

    def get_last_message_id(self, session_id: str) -> int | None:
        row = self.db.fetchone(
            """
            SELECT id FROM messages
            WHERE session_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (session_id,),
        )
        return int(row["id"]) if row else None

    def list_sessions(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id, title, created_at, updated_at, memory_scanned_until_message_id
            FROM sessions
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [
            {
                "id": row["id"],
                "title": row["title"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "memory_scanned_until_message_id": row["memory_scanned_until_message_id"],
            }
            for row in rows
        ]

    def _row_to_message(self, row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "role": row["role"],
            "kind": row["kind"],
            "content": row["content"] or "",
            "tool_name": row["tool_name"],
            "tool_args": json.loads(row["tool_args_json"] or "{}"),
            "tool_call_id": row["tool_call_id"],
            "created_at": row["created_at"],
        }
