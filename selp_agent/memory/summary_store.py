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
        row = self.db.fetchone(
            """
            SELECT id, session_id, summary_text, source_until_message_id, created_at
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
            "summary_text": self.strip_legacy_prefix(row["summary_text"] or ""),
            "source_until_message_id": row["source_until_message_id"] or 0,
            "created_at": row["created_at"],
        }

    def replace_summary(
        self,
        session_id: str,
        summary_text: str,
        source_until_message_id: int,
    ) -> int:
        """替换该 session 所有摘要为一条新摘要（同一事务内删旧插新）。

        “一个会话只留最新一版”是有意为之，不是漏写：上下文组装只需要最新那一版。
        代价是历史版本不保留，而 fork_session 继承摘要要求「边界 <= 分支点」：
        分支点落在两次压缩之间时，没有任何旧版可以对应，只能丢弃摘要。
        如果以后要让分支总能继承摘要，应当“新增版本表并保留”，
        而不是改成“分支时直接沿用最新摘要、把边界推到新会话末尾”：
        那会让摘要覆盖到分支点以外，把分支本不应继承的历史也带进去。
        """
        summary_text = self.strip_legacy_prefix(summary_text)
        now = time.time()
        with self.db._lock:
            self.db._conn.execute(
                "DELETE FROM session_summaries WHERE session_id = ?",
                (session_id,),
            )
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
            "替换会话摘要: session_id=%s summary_id=%s source_until_message_id=%s",
            session_id,
            summary_id,
            source_until_message_id,
        )
        return summary_id
