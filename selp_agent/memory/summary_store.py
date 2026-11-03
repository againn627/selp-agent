"""会话摘要存储。"""

from __future__ import annotations

import time
from typing import Any


class SummaryStore:
    # 旧版摘要把展示用的包装语一起存进了 summary_text，与 build_context 的标题叠加；
    # 读取时统一剥掉，新写入的摘要只存正文。
    LEGACY_PREFIXES = (
        "以下是当前会话较早阶段的压缩摘要，请后续基于该摘要继续对话：",
        "【当前会话摘要】",
    )

    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("summary")

    @classmethod
    def strip_legacy_prefix(cls, text: str) -> str:
        result = (text or "").strip()
        changed = True
        while changed:
            changed = False
            for prefix in cls.LEGACY_PREFIXES:
                if result.startswith(prefix):
                    result = result[len(prefix):].lstrip("\n")
                    changed = True
        return result

    def get_latest_summary(self, session_id: str) -> dict[str, Any] | None:
        """最新一版摘要 = 边界最大的那一版（摘要只追加，边界单调递增）。"""
        row = self.db.fetchone(
            """
            SELECT id, session_id, summary_text, source_until_message_id, created_at
            FROM session_summaries
            WHERE session_id = ?
            ORDER BY source_until_message_id DESC, id DESC
            LIMIT 1
            """,
            (session_id,),
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "summary_text": self.strip_legacy_prefix(row["summary_text"] or ""),
            "source_until_message_id": row["source_until_message_id"] or 0,
            "created_at": row["created_at"],
        }

    def get_summary_for_boundary(self, session_id: str, until_message_id: int) -> dict[str, Any] | None:
        """边界不超过 until_message_id 的版本里，边界最大的那一版。

        供记忆提取任务使用：任务只覆盖到 until_message_id，
        边界更大的摘要包含任务范围之外的内容，不能引用（conversation.get_summary 有同样的守卫）。
        """
        row = self.db.fetchone(
            """
            SELECT id, session_id, summary_text, source_until_message_id, created_at
            FROM session_summaries
            WHERE session_id = ? AND source_until_message_id > 0
              AND source_until_message_id <= ?
            ORDER BY source_until_message_id DESC, id DESC
            LIMIT 1
            """,
            (session_id, until_message_id),
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "summary_text": self.strip_legacy_prefix(row["summary_text"] or ""),
            "source_until_message_id": row["source_until_message_id"] or 0,
            "created_at": row["created_at"],
        }

    def save_summary(
        self,
        session_id: str,
        summary_text: str,
        source_until_message_id: int,
    ) -> int:
        """追加一版摘要，不删除历史版本，也不设有效期。

        摘要历史有三个消费方，各自取所需：
        - 上下文组装：get_latest_summary，取边界最大的最新一版；
        - 记忆提取：get_summary_for_boundary，取「边界 <= 任务边界」的版本；
        - 分支继承：fork_session，取「边界 <= 分支点」的版本。
        后两者决定了历史版本必须保留——分支点落在两次压缩之间时，
        也能拿到边界恰好匹配的旧版，而不是丢弃摘要、全量重建上下文。
        """
        summary_text = self.strip_legacy_prefix(summary_text)
        now = time.time()
        with self.db._lock:
            cursor = self.db._conn.execute(
                """
                INSERT INTO session_summaries (
                    session_id, summary_text, source_until_message_id, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    session_id,
                    summary_text,
                    source_until_message_id,
                    now,
                ),
            )
            self.db._conn.commit()
        summary_id = int(cursor.lastrowid)
        self.logger.info(
            "保存会话摘要: session_id=%s summary_id=%s source_until_message_id=%s",
            session_id,
            summary_id,
            source_until_message_id,
        )
        return summary_id
