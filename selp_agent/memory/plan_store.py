"""执行计划存储。"""

from __future__ import annotations

import json
import secrets
import time
from typing import Any

_ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def _gen_id(length: int) -> str:
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(length))


class PlanStore:
    """plans 表读写，自动建表。"""

    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("plan")
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS plans (
                plan_id     TEXT PRIMARY KEY,
                session_id  TEXT NOT NULL,
                plan_name   TEXT,
                status      TEXT NOT NULL DEFAULT 'active',
                steps       TEXT NOT NULL DEFAULT '[]',
                created_at  REAL NOT NULL,
                updated_at  REAL NOT NULL
            )
            """
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_plans_session_id ON plans(session_id)"
        )
        # sessions 表添加 current_plan_id 列
        cols = self.db.fetchall("PRAGMA table_info(sessions)")
        col_names = [c[1] for c in cols]
        if "current_plan_id" not in col_names:
            self.db.execute("ALTER TABLE sessions ADD COLUMN current_plan_id TEXT")
            self.logger.info("已添加 sessions.current_plan_id 列")

    # ------------------------------------------------------------------

    def create_plan(self, session_id: str, plan_name: str, steps: list[dict]) -> dict:
        plan_id = _gen_id(10)
        now = time.time()
        for step in steps:
            if not step.get("id"):
                step["id"] = _gen_id(6)
            if not step.get("status"):
                step["status"] = "pending"
        self.db.execute(
            """
            INSERT INTO plans (plan_id, session_id, plan_name, status, steps, created_at, updated_at)
            VALUES (?, ?, ?, 'active', ?, ?, ?)
            """,
            (plan_id, session_id, plan_name, json.dumps(steps, ensure_ascii=False), now, now),
        )
        self.set_current_plan(session_id, plan_id)
        self.logger.info("创建计划: plan_id=%s session_id=%s name=%s steps=%d",
                         plan_id, session_id, plan_name, len(steps))
        return {"plan_id": plan_id, "plan_name": plan_name, "status": "active", "steps": steps}

    def update_steps(self, plan_id: str, steps: list[dict]) -> dict | None:
        plan = self.get_plan(plan_id)
        if not plan:
            return None
        existing = {s["id"]: s for s in plan["steps"]}
        for step in steps:
            sid = step.get("id")
            if sid and sid in existing:
                existing[sid].update(step)
            else:
                if not sid:
                    step["id"] = _gen_id(6)
                if not step.get("status"):
                    step["status"] = "pending"
                plan["steps"].append(step)
        now = time.time()
        self.db.execute(
            "UPDATE plans SET steps = ?, updated_at = ? WHERE plan_id = ?",
            (json.dumps(plan["steps"], ensure_ascii=False), now, plan_id),
        )
        return self.get_plan(plan_id)

    def get_plan(self, plan_id: str) -> dict | None:
        row = self.db.fetchone(
            "SELECT plan_id, session_id, plan_name, status, steps, created_at, updated_at FROM plans WHERE plan_id = ?",
            (plan_id,),
        )
        if not row:
            return None
        return self._row_to_plan(row)

    def get_current_plan(self, session_id: str) -> dict | None:
        row = self.db.fetchone(
            "SELECT current_plan_id FROM sessions WHERE id = ?",
            (session_id,),
        )
        if not row or not row["current_plan_id"]:
            return None
        return self.get_plan(row["current_plan_id"])

    def set_current_plan(self, session_id: str, plan_id: str | None) -> None:
        self.db.execute(
            "UPDATE sessions SET current_plan_id = ? WHERE id = ?",
            (plan_id, session_id),
        )

    def finish_plan(self, plan_id: str) -> dict | None:
        now = time.time()
        self.db.execute(
            "UPDATE plans SET status = 'completed', updated_at = ? WHERE plan_id = ?",
            (now, plan_id),
        )
        return self.get_plan(plan_id)

    def stop_plan(self, plan_id: str) -> dict | None:
        now = time.time()
        self.db.execute(
            "UPDATE plans SET status = 'stopped', updated_at = ? WHERE plan_id = ?",
            (now, plan_id),
        )
        return self.get_plan(plan_id)

    def delete_session_plans(self, session_id: str) -> None:
        self.db.execute("DELETE FROM plans WHERE session_id = ?", (session_id,))
        self.logger.info("清理会话计划: session_id=%s", session_id)

    def _row_to_plan(self, row) -> dict:
        return {
            "plan_id": row["plan_id"],
            "session_id": row["session_id"],
            "plan_name": row["plan_name"] or "",
            "status": row["status"],
            "steps": json.loads(row["steps"] or "[]"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
