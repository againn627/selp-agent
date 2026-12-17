"""持久备注：选中文字加上用户备注，锚点按来源原文的偏移保存。

短备注正文直接存 note_text；超过 NOTE_INLINE_LIMIT 的正文落盘到附件目录，
表里只留 note_path，避免长文本常驻 SQLite。读取时按 note_path 回填 note_text，
对上层接口保持统一。
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path

from ..attachments import ATTACHMENTS_DIR

# 超过这个字符数，备注正文落盘而非内联存储。
NOTE_INLINE_LIMIT = 500


def _anchor_hash(
    session_id: str | None,
    message_id: str | None,
    target_path: str | None,
    anchor_start: int,
    anchor_end: int,
    selected_text: str,
) -> str:
    """锚点唯一标识：同一处选中只允许一条备注，重复添加不会覆盖已有备注。"""
    raw = json.dumps(
        [
            session_id or "",
            message_id or "",
            target_path or "",
            anchor_start,
            anchor_end,
            selected_text,
        ],
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _store_note_file(text: str) -> str:
    """把长备注正文写到附件目录，按内容 hash 去重，返回绝对路径。"""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    target = ATTACHMENTS_DIR / f"note-{digest}.md"
    if not target.exists():
        target.write_text(text, encoding="utf-8")
    return str(target)


class AnnotationStore:
    def __init__(self, db):
        self.db = db

    def _to_dict(self, row) -> dict:
        item = {
            "id": row["id"],
            "session_id": row["session_id"],
            "message_id": row["message_id"],
            "target_path": row["target_path"],
            "anchor_start": row["anchor_start"],
            "anchor_end": row["anchor_end"],
            "selected_text": row["selected_text"],
            "note_text": row["note_text"],
            "note_path": row["note_path"],
            "content_hash": row["content_hash"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if item["note_path"]:
            try:
                item["note_text"] = Path(item["note_path"]).read_text(encoding="utf-8")
            except OSError:
                item["note_text"] = ""
        return item

    @staticmethod
    def _prepare_note(note_text: str) -> tuple[str, str | None]:
        note_text = note_text or ""
        if len(note_text) > NOTE_INLINE_LIMIT:
            return "", _store_note_file(note_text)
        return note_text, None

    def add(
        self,
        *,
        session_id: str | None,
        message_id: str | None,
        target_path: str | None,
        anchor_start: int,
        anchor_end: int,
        selected_text: str,
        note_text: str,
    ) -> dict:
        digest = _anchor_hash(
            session_id, message_id, target_path, anchor_start, anchor_end, selected_text
        )
        inline, note_path = self._prepare_note(note_text)
        now = time.time()
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM annotations WHERE content_hash = ?", (digest,)
            ).fetchone()
            if existing:
                return self._to_dict(existing)
            ann_id = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO annotations
                   (id, session_id, message_id, target_path, anchor_start, anchor_end,
                    selected_text, note_text, note_path, content_hash, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    ann_id, session_id, message_id, target_path, anchor_start, anchor_end,
                    selected_text, inline, note_path, digest, now, now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM annotations WHERE id = ?", (ann_id,)
            ).fetchone()
        return self._to_dict(row)

    def update_note(self, annotation_id: str, note_text: str) -> dict | None:
        inline, note_path = self._prepare_note(note_text)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE annotations SET note_text = ?, note_path = ?, updated_at = ? WHERE id = ?",
                (inline, note_path, time.time(), annotation_id),
            )
            row = conn.execute(
                "SELECT * FROM annotations WHERE id = ?", (annotation_id,)
            ).fetchone()
        return self._to_dict(row) if row else None

    def delete(self, annotation_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))

    def get(self, annotation_id: str) -> dict | None:
        row = self.db.fetchone(
            "SELECT * FROM annotations WHERE id = ?", (annotation_id,)
        )
        return self._to_dict(row) if row else None

    def list(
        self,
        *,
        session_id: str | None = None,
        target_path: str | None = None,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[object] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if target_path is not None:
            clauses.append("target_path = ?")
            params.append(target_path)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.db.fetchall(
            f"SELECT * FROM annotations{where} ORDER BY updated_at DESC", tuple(params)
        )
        return [self._to_dict(row) for row in rows]
