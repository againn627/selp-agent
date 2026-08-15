"""执行计划上下文注入。"""

from __future__ import annotations

from typing import Any

_STEP_ICONS = {"pending": "○", "in_progress": "▶", "completed": "✓"}


def build_plan_context(plan: dict[str, Any] | None) -> str:
    """把当前计划状态注入 system prompt。"""
    if not plan or plan.get("status") not in ("active",):
        return ""

    steps = plan.get("steps", [])
    if not steps:
        return ""

    lines = [f"【当前执行计划】{plan.get('plan_name', '')}"]
    for step in steps:
        icon = _STEP_ICONS.get(step.get("status", "pending"), "○")
        lines.append(f"  {icon} [{step.get('id', '')}] {step.get('name', '')}")

    lines.append("")
    lines.append("提示：完成步骤后用 plan(action=update) 更新状态为 completed；全部完成后用 plan(action=finish) 结束计划。")
    return "\n".join(lines)
