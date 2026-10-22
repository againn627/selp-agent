"""Persist one immutable file-change report per agent run."""

from __future__ import annotations

import json


class ChangeStore:
    def __init__(self, db):
        self.db = db

    def save(self, run_id: str, session_id: str, user_message_id: int, changes: list[dict], partial: bool) -> None:
        summary = [{key: item[key] for key in ("path", "status", "added", "deleted", "added_chars", "deleted_chars", "note")} for item in changes]
        self.db.execute(
            "INSERT INTO run_changes (run_id, session_id, user_message_id, summary_json, details_json, partial) VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, session_id, user_message_id, json.dumps(summary, ensure_ascii=False), json.dumps(changes, ensure_ascii=False), int(partial)),
        )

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
