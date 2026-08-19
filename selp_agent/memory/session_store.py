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
        sub_session_id: str | None = None,
    ) -> int:
        now = time.time()
        payload = json.dumps(tool_args or {}, ensure_ascii=False)
        cursor = self.db.execute(
            """
            INSERT INTO messages (
                session_id, role, kind, content, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, role, kind, content, tool_name, payload, tool_call_id, sub_session_id, now),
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

    def get_recent_messages(
        self,
        session_id: str,
        limit: int = 30,
        before_message_id: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, role, kind, content, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
            FROM messages
            WHERE session_id = ?
        """
        params: list[Any] = [session_id]
        if before_message_id is not None:
            sql += " AND id < ?"
            params.append(before_message_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = self.db.fetchall(sql, tuple(params))
        return [self._row_to_message(row) for row in reversed(rows)]

    def count_user_messages(self, session_id: str) -> int:
        row = self.db.fetchone(
            """
            SELECT COUNT(*) AS message_count
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            """,
            (session_id,),
        )
        return int(row["message_count"]) if row else 0

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, title, created_at, updated_at
            FROM sessions
            WHERE id = ?
            """,
            (session_id,),
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_first_user_message(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, role, kind, content, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            ORDER BY id ASC
            LIMIT 1
            """,
            (session_id,),
        )
        return self._row_to_message(row) if row else None

    def update_default_title(self, session_id: str, title: str) -> bool:
        cursor = self.db.execute(
            """
            UPDATE sessions
            SET title = ?, updated_at = ?
            WHERE id = ? AND (title IN ('默认会话', '新会话') OR TRIM(title) = '')
            """,
            (title, time.time(), session_id),
        )
        updated = cursor.rowcount > 0
        if updated:
            self.logger.info("生成会话标题: session_id=%s title=%s", session_id, title)
        return updated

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

    def delete_session(self, session_id: str) -> bool:
        self.db.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.logger.info("删除会话: session_id=%s", session_id)
        return True

    def get_messages_since(
        self,
        session_id: str,
        after_message_id: int = 0,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, role, kind, content, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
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

    def list_sessions(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id, title, created_at, updated_at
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
            "sub_session_id": row["sub_session_id"],
            "created_at": row["created_at"],
        }
