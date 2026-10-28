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

    def create_session(self, project_id: str, title: str = "默认会话") -> str:
        session_id = str(uuid.uuid4())
        now = time.time()
        self.db.execute(
            """
            INSERT INTO sessions (id, project_id, title, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_id, project_id, title, now, now),
        )
        self.logger.info("创建会话: session_id=%s title=%s", session_id, title)
        return session_id

    def touch_session(self, session_id: str) -> None:
        self.db.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (time.time(), session_id),
        )

    def update_context_tokens(self, session_id: str, tokens: int, estimated: bool) -> None:
        self.db.execute(
            "UPDATE sessions SET context_tokens = ?, context_tokens_estimated = ? WHERE id = ?",
            (tokens, int(estimated), session_id),
        )

    def invalidate_context_tokens(self, session_id: str) -> None:
        self.db.execute(
            "UPDATE sessions SET context_tokens = NULL, context_tokens_estimated = 1 WHERE id = ?",
            (session_id,),
        )

    def record_usage(self, session_id: str, prompt_tokens: int, cached_tokens: int | None) -> None:
        """Persist the latest main-agent request, including an unknown cache count."""
        self.db.execute(
            """INSERT INTO session_usage (session_id, prompt_tokens, cached_tokens) VALUES (?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET
                   prompt_tokens = excluded.prompt_tokens, cached_tokens = excluded.cached_tokens""",
            (session_id, prompt_tokens, cached_tokens),
        )

    def get_cache_hit_rate(self, session_id: str) -> float | None:
        row = self.db.fetchone(
            "SELECT prompt_tokens, cached_tokens FROM session_usage WHERE session_id = ?", (session_id,),
        )
        if not row or row["cached_tokens"] is None or row["prompt_tokens"] <= 0:
            return None
        return min(1.0, max(0.0, row["cached_tokens"] / row["prompt_tokens"]))

    def move_session(self, session_id: str, project_id: str) -> bool:
        """将会话归属切换到另一个项目，不改动会话消息。"""
        cursor = self.db.execute(
            "UPDATE sessions SET project_id = ? WHERE id = ?",
            (project_id, session_id),
        )
        if cursor.rowcount > 0:
            self.logger.info("移动会话: session_id=%s project_id=%s", session_id, project_id)
        return cursor.rowcount > 0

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
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
        event_ids: list[str] | None = None,
    ) -> int:
        now = time.time()
        args_json = json.dumps(tool_args or {}, ensure_ascii=False)
        cursor = self.db.execute(
            """
            INSERT INTO messages (
                session_id, role, kind, content, code, attachments, event_ids,
                tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, role, kind, content, code, json.dumps(attachments or [], ensure_ascii=False),
             json.dumps(event_ids or [], ensure_ascii=False), tool_name, args_json, tool_call_id, sub_session_id, now),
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
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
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

    def get_user_turns(self, session_id: str) -> list[dict[str, Any]]:
        """Return a lightweight index of every user turn for navigation."""
        rows = self.db.fetchall(
            """
            SELECT id, content, created_at
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            ORDER BY id ASC
            """,
            (session_id,),
        )
        return [
            {
                "id": row["id"],
                "content": str(row["content"] or "")[:200],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, project_id, title, created_at, updated_at, context_tokens, context_tokens_estimated
            FROM sessions
            WHERE id = ?
            """,
            (session_id,),
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "context_tokens": row["context_tokens"],
            "context_tokens_estimated": bool(row["context_tokens_estimated"]),
        }

    def get_first_user_message(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            ORDER BY id ASC
            LIMIT 1
            """,
            (session_id,),
        )
        return self._row_to_message(row) if row else None

    def rewind_latest_user_message(
        self,
        session_id: str,
        message_id: int,
        allowed_tools: set[str],
    ) -> str:
        """Delete the latest read-only turn and return its user message text."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT id, content FROM messages
                WHERE session_id = ? AND id = ? AND kind = 'user'
                """,
                (session_id, message_id),
            ).fetchone()
            latest = conn.execute(
                """
                SELECT MAX(id) AS id FROM messages
                WHERE session_id = ? AND kind = 'user'
                """,
                (session_id,),
            ).fetchone()
            if not row or not latest or latest["id"] != message_id:
                raise ValueError("只能重新编辑最后一条用户消息")

            summary = conn.execute(
                """
                SELECT source_until_message_id FROM session_summaries
                WHERE session_id = ? ORDER BY id DESC LIMIT 1
                """,
                (session_id,),
            ).fetchone()
            if summary and summary["source_until_message_id"] >= message_id:
                raise ValueError("该消息已进入历史摘要，不能重新编辑")

            tools = {
                item["tool_name"]
                for item in conn.execute(
                    """
                    SELECT DISTINCT tool_name FROM messages
                    WHERE session_id = ? AND id > ? AND kind = 'tool_call'
                    """,
                    (session_id, message_id),
                ).fetchall()
                if item["tool_name"]
            }
            if not tools.issubset(allowed_tools):
                raise ValueError("该轮对话执行过可能修改状态的工具，不能重新编辑")

            sub_session_ids = [
                item["sub_session_id"]
                for item in conn.execute(
                    """
                    SELECT DISTINCT sub_session_id FROM messages
                    WHERE session_id = ? AND id >= ? AND sub_session_id IS NOT NULL
                    """,
                    (session_id, message_id),
                ).fetchall()
            ]
            conn.execute(
                "DELETE FROM messages WHERE session_id = ? AND id >= ?",
                (session_id, message_id),
            )
            conn.executemany(
                "DELETE FROM sub_sessions WHERE id = ?",
                [(sub_session_id,) for sub_session_id in sub_session_ids],
            )
            conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (time.time(), session_id),
            )
        self.logger.info("回退最后一轮消息: session_id=%s message_id=%s", session_id, message_id)
        return row["content"] or ""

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
            SELECT id, project_id, title, created_at, updated_at, context_tokens, context_tokens_estimated
            FROM sessions
            WHERE archived_at IS NULL
            ORDER BY updated_at DESC
            LIMIT 1
            """,
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "context_tokens": row["context_tokens"],
            "context_tokens_estimated": bool(row["context_tokens_estimated"]),
        }

    def delete_session(self, session_id: str) -> bool:
        cursor = self.db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.logger.info("删除会话: session_id=%s", session_id)
        return cursor.rowcount > 0

    def set_archived(self, session_id: str, archived: bool) -> bool:
        now = time.time()
        cursor = self.db.execute(
            "UPDATE sessions SET archived_at = ?, updated_at = ? WHERE id = ?",
            (now if archived else None, now, session_id),
        )
        return cursor.rowcount > 0

    def get_messages_since(
        self,
        session_id: str,
        after_message_id: int = 0,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at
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

    def list_sessions(self, limit: int = 100, project_id: str | None = None, archived: bool | None = False) -> list[dict[str, Any]]:
        conditions = []
        params: list[Any] = []
        if project_id:
            conditions.append("s.project_id = ?")
            params.append(project_id)
        if archived is not None:
            conditions.append("s.archived_at IS NOT NULL" if archived else "s.archived_at IS NULL")
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        params.append(limit)
        rows = self.db.fetchall(
            f"""
            SELECT s.id, s.project_id, s.title, s.created_at, s.updated_at, s.archived_at,
                   s.context_tokens, s.context_tokens_estimated,
                   (SELECT substr(content, 1, 500) FROM messages
                    WHERE session_id = s.id AND role = 'user' AND kind = 'user'
                    ORDER BY id ASC LIMIT 1) AS preview
            FROM sessions s
            {where}
            ORDER BY {'s.archived_at' if archived else 's.updated_at'} DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [
            {
                "id": row["id"],
                "project_id": row["project_id"],
                "title": row["title"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "archived_at": row["archived_at"],
                "preview": row["preview"] or "",
                "context_tokens": row["context_tokens"],
                "context_tokens_estimated": bool(row["context_tokens_estimated"]),
            }
            for row in rows
        ]

    def list_archived_sessions(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT s.id, s.project_id, s.title, s.created_at, s.updated_at, s.archived_at,
                   COALESCE((SELECT m.created_at FROM messages m
                             WHERE m.session_id = s.id ORDER BY m.id DESC LIMIT 1), s.created_at)
                   AS session_time
            FROM sessions s
            WHERE s.archived_at IS NOT NULL
            ORDER BY s.archived_at DESC
            """
        )
        return [dict(row) for row in rows]

    def _row_to_message(self, row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "role": row["role"],
            "kind": row["kind"],
            "content": row["content"] or "",
            "code": row["code"],
            "attachments": json.loads(row["attachments"] or "[]"),
            "event_ids": json.loads(row["event_ids"] or "[]"),
            "tool_name": row["tool_name"],
            "tool_args": json.loads(row["tool_args_json"] or "{}"),
            "tool_call_id": row["tool_call_id"],
            "sub_session_id": row["sub_session_id"],
            "created_at": row["created_at"],
        }
