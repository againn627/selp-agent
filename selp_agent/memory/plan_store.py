"""执行计划存储。"""

from __future__ import annotations

import json
import secrets
import time

from ..plan_format import (
    MAX_STEPS,
    PLAN_ACTIVE,
    PLAN_COMPLETED,
    PLAN_STOPPED,
    STEP_COMPLETED,
    STEP_IN_PROGRESS,
    STEP_PENDING,
    STEP_SKIPPED,
    STEP_STATUSES,
    is_all_completed,
)

_ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


class PlanStoreError(ValueError):
    """计划操作被拒绝（参数或状态不合法），消息可直接回给模型。"""


def _gen_id(length: int) -> str:
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(length))


class PlanStore:
    """plans 表读写；表结构由 MemoryStore 统一建立。"""

    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("plan")

    # ------------------------------------------------------------------

    def create_plan(self, session_id: str, plan_name: str, steps: list[dict]) -> dict:
        plan_name = (plan_name or "").strip()
        if not plan_name:
            raise PlanStoreError("plan_name 不能为空")
        if not steps:
            raise PlanStoreError("steps 不能为空")
        if len(steps) > MAX_STEPS:
            raise PlanStoreError(f"steps 最多 {MAX_STEPS} 项，当前 {len(steps)} 项，请拆分为更小的计划")

        normalized: list[dict] = []
        seen_ids: set[str] = set()
        for index, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                raise PlanStoreError(f"第 {index} 步格式错误，每步应为对象")
            name = str(step.get("name") or "").strip()
            if not name:
                raise PlanStoreError(f"第 {index} 步缺少 name")
            status = step.get("status") or STEP_PENDING
            if status not in STEP_STATUSES:
                raise PlanStoreError(
                    f"第 {index} 步状态 {status!r} 不合法，可选：{'/'.join(STEP_STATUSES)}"
                )
            step_id = str(step.get("id") or "").strip()
            if not step_id or step_id in seen_ids:
                step_id = self._unique_id(seen_ids)
            seen_ids.add(step_id)
            normalized.append({"id": step_id, "name": name, "status": status})

        # 单会话只保留一个当前计划：新建时自动收掉旧的 active 计划，不丢信息。
        previous = self.get_current_plan(session_id)
        stopped_name = ""
        if previous and previous.get("status") == PLAN_ACTIVE:
            self.stop_plan(previous["plan_id"])
            stopped_name = previous.get("plan_name", "")

        plan_id = _gen_id(10)
        now = time.time()
        self.db.execute(
            """
            INSERT INTO plans (plan_id, session_id, plan_name, status, steps, created_at, updated_at)
            VALUES (?, ?, ?, 'active', ?, ?, ?)
            """,
            (plan_id, session_id, plan_name, json.dumps(normalized, ensure_ascii=False), now, now),
        )
        self.set_current_plan(session_id, plan_id)
        self.logger.info("创建计划: plan_id=%s session_id=%s name=%s steps=%d",
                         plan_id, session_id, plan_name, len(normalized))
        return {"plan_id": plan_id, "plan_name": plan_name, "status": PLAN_ACTIVE,
                "steps": normalized, "stopped_plan_name": stopped_name}

    def update_steps(self, plan_id: str, steps: list[dict]) -> dict:
        """按 id 修改已有步骤，或无 id 时追加新步骤；全部完成则自动收尾。

        规则：有 id 就是“改”，没有 id 就是“加”，不靠字段形态猜意图。
        """
        plan = self.get_plan(plan_id)
        if not plan:
            raise PlanStoreError("计划不存在")
        if plan["status"] == PLAN_STOPPED:
            raise PlanStoreError(
                f"计划「{plan['plan_name']}」已停止，不能继续更新；请用 plan(action=create) 新建计划。"
            )

        existing = {s["id"]: s for s in plan["steps"]}
        valid_ids = "、".join(existing) or "（无）"
        for index, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                raise PlanStoreError(f"第 {index} 项格式错误，每项应为对象")
            step_id = str(step.get("id") or "").strip()
            name = str(step.get("name") or "").strip()
            status = step.get("status")
            if status is not None and status not in STEP_STATUSES:
                raise PlanStoreError(
                    f"第 {index} 项状态 {status!r} 不合法，可选：{'/'.join(STEP_STATUSES)}"
                )
            if step_id:
                if step_id not in existing:
                    raise PlanStoreError(
                        f"第 {index} 项 id {step_id!r} 不存在，当前步骤 id：{valid_ids}。"
                        "修改已有步骤要写对 id；新增步骤不要写 id。"
                    )
                if status is not None:
                    existing[step_id]["status"] = status
                if name:
                    existing[step_id]["name"] = name
            elif name:
                new_id = self._unique_id(existing.keys())
                existing[new_id] = {"id": new_id, "name": name, "status": status or STEP_PENDING}
            else:
                raise PlanStoreError(
                    f"第 {index} 项既没有 id 也没有 name。修改步骤写 id；新增步骤写 name。"
                )

        updated_steps = list(existing.values())
        now = time.time()
        was_active = plan["status"] == PLAN_ACTIVE
        all_done = is_all_completed(updated_steps)
        # 全部完成 → 自动收尾；否则（含对已结束计划的追加）回到 active，
        # 让“计划变更”不需要额外一步 resurrect。
        status = PLAN_COMPLETED if all_done else PLAN_ACTIVE
        self.db.execute(
            "UPDATE plans SET steps = ?, status = ?, updated_at = ? WHERE plan_id = ?",
            (json.dumps(updated_steps, ensure_ascii=False), status, now, plan_id),
        )
        result = self.get_plan(plan_id) or {}
        result["auto_finished"] = all_done and was_active
        result["reactivated"] = not was_active and not all_done
        return result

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
        """结束计划；只剩最后一步未完成时视为正常收尾标为 completed，
        否则剩余未完成步骤标记为 skipped。"""
        plan = self.get_plan(plan_id)
        if not plan:
            return None
        steps = plan["steps"]
        unfinished = [(i, s) for i, s in enumerate(steps) if s.get("status") != STEP_COMPLETED]
        if len(unfinished) == 1 and unfinished[0][0] == len(steps) - 1:
            # 唯一未完成项恰好是最后一步：正常收尾，无需模型再调一次 update。
            steps[-1]["status"] = STEP_COMPLETED
        else:
            for _, step in unfinished:
                step["status"] = STEP_SKIPPED
        self.db.execute(
            "UPDATE plans SET status = 'completed', steps = ?, updated_at = ? WHERE plan_id = ?",
            (json.dumps(steps, ensure_ascii=False), time.time(), plan_id),
        )
        return self.get_plan(plan_id)

    def stop_plan(self, plan_id: str) -> dict | None:
        """放弃计划；进行中的步骤退回 pending，已完成的保持 completed。"""
        plan = self.get_plan(plan_id)
        if not plan:
            return None
        for step in plan["steps"]:
            if step.get("status") == STEP_IN_PROGRESS:
                step["status"] = STEP_PENDING
        self.db.execute(
            "UPDATE plans SET status = 'stopped', steps = ?, updated_at = ? WHERE plan_id = ?",
            (json.dumps(plan["steps"], ensure_ascii=False), time.time(), plan_id),
        )
        return self.get_plan(plan_id)

    # ------------------------------------------------------------------

    @staticmethod
    def _unique_id(taken) -> str:
        taken = set(taken)
        while True:
            candidate = _gen_id(6)
            if candidate not in taken:
                return candidate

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
