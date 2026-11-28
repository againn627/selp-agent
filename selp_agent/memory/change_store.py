"""Persist one immutable file-change report per agent run."""

from __future__ import annotations

import json


class ChangeStore:
    def __init__(self, db):
        self.db = db

    def save(self, run_id: str, session_id: str, user_message_id: int, changes: list[dict], partial: bool) -> None:
        summary = [{key: item[key] for key in ("path", "status", "added", "deleted", "added_chars", "deleted_chars", "note")} for item in changes]
        summary_json = json.dumps(summary, ensure_ascii=False)
        details_json = json.dumps(changes, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO run_changes (run_id, session_id, user_message_id, summary_json, details_json, partial) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(run_id) DO UPDATE SET summary_json=excluded.summary_json, details_json=excluded.details_json, partial=excluded.partial",
                (run_id, session_id, user_message_id, summary_json, details_json, int(partial)),
            )
            conn.execute("""UPDATE run_attempts SET changes_summary_json=?,changes_details_json=?,changes_partial=?
                WHERE run_id=? AND attempt_no=(SELECT attempt_no FROM runs WHERE id=?)""",
                         (summary_json, details_json, int(partial), run_id, run_id))

    def list(self, session_id: str) -> list[dict]:
        rows = self.db.fetchall(
            "SELECT run_id, user_message_id, summary_json, partial FROM run_changes WHERE session_id = ? ORDER BY user_message_id",
            (session_id,),
        )
        return [
            {"run_id": row["run_id"], "user_message_id": row["user_message_id"], "files": json.loads(row["summary_json"]), "partial": bool(row["partial"])}
            for row in rows
        ]

    def get(self, session_id: str, run_id: str) -> dict | None:
        row = self.db.fetchone(
            "SELECT details_json, partial FROM run_changes WHERE session_id = ? AND run_id = ?",
            (session_id, run_id),
        )
        return {"files": json.loads(row["details_json"]), "partial": bool(row["partial"])} if row else None
