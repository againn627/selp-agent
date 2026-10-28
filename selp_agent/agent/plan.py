"""执行计划上下文注入。"""

from __future__ import annotations

from typing import Any

from ..plan_format import PLAN_ACTIVE, format_steps, is_all_completed


def build_plan_context(plan: dict[str, Any] | None) -> str:
    """把当前计划状态注入 system prompt。"""
    if not plan or plan.get("status") != PLAN_ACTIVE:
        return ""

    steps = plan.get("steps", [])
    if not steps:
        return ""

    lines = [f"【当前执行计划】{plan.get('plan_name', '')}", format_steps(steps), ""]
    if is_all_completed(steps):
        lines.append(
            "提示：步骤已全部完成，调用 plan(action=finish) 结束计划；"
            "需要追加或调整步骤时直接调用 plan(action=update)。"
        )
    else:
        lines.append(
            "提示：推进步骤用 plan(action=update)，写 [id] 对应的步骤 id；"
            "全部步骤完成时计划会自动结束；计划有变更可随时追加或调整步骤，"
            "提前收尾用 plan(action=finish)，放弃用 plan(action=stop)。"
        )
    return "\n".join(lines)


def plan_needs_reset(plan: dict[str, Any] | None) -> bool:
    """计划已不在 active，但会话指针还指着它，需要在新一轮开始前清掉。"""
    return bool(plan) and plan.get("status") != PLAN_ACTIVE
