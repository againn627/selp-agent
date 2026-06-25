"""会话摘要存储。"""

from __future__ import annotations

import json
import time
from typing import Any


class SummaryStore:
    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("summary")

    def get_latest_summary(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, session_id, summary_text, open_tasks_json, source_until_message_id, created_at
            FROM session_summaries
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (session_id,),
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "summary_text": row["summary_text"] or "",
            "open_tasks": json.loads(row["open_tasks_json"] or "[]"),
            "source_until_message_id": row["source_until_message_id"] or 0,
            "created_at": row["created_at"],
        }

    def get_all_summaries(self, session_id: str) -> list[dict[str, Any]]:
        """获取该 session 的所有摘要，按时间正序排列（最早的在前）。"""
        rows = self.db.fetchall(
            """
            SELECT id, session_id, summary_text, open_tasks_json, source_until_message_id, created_at
            FROM session_summaries
            WHERE session_id = ?
            ORDER BY id ASC
            """,
            (session_id,),
        )
        result = []
        for row in rows:
            result.append({
                "id": row["id"],
                "session_id": row["session_id"],
                "summary_text": row["summary_text"] or "",
                "open_tasks": json.loads(row["open_tasks_json"] or "[]"),
                "source_until_message_id": row["source_until_message_id"] or 0,
                "created_at": row["created_at"],
            })
        return result

    def add_summary(
        self,
        session_id: str,
        summary_text: str,
        open_tasks: list[str] | None,
        source_until_message_id: int,
    ) -> int:
        now = time.time()
        cursor = self.db.execute(
            """
            INSERT INTO session_summaries (
                session_id, summary_text, open_tasks_json, source_until_message_id, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                session_id,
                summary_text,
                json.dumps(open_tasks or [], ensure_ascii=False),
                source_until_message_id,
                now,
            ),
        )
        summary_id = int(cursor.lastrowid)
        self.logger.info(
            "写入会话摘要: session_id=%s summary_id=%s source_until_message_id=%s",
            session_id,
            summary_id,
            source_until_message_id,
        )
        return summary_id

    def delete_summaries_after(self, session_id: str, after_message_id: int) -> int:
        """删除 source_until_message_id 大于指定值的摘要，返回删除条数。"""
        cursor = self.db.execute(
            "DELETE FROM session_summaries WHERE session_id = ? AND source_until_message_id > ?",
            (session_id, after_message_id),
        )
        deleted = cursor.rowcount
        if deleted:
            self.logger.info(
                "删除摘要: session_id=%s after_message_id=%s deleted=%s",
                session_id, after_message_id, deleted,
            )
        return deleted
