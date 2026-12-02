"""执行计划的常量与步骤格式化。

放在顶层而不是放进 agent/ 或 memory/，避免存储层反过来依赖 agent 包。
"""

from __future__ import annotations

from typing import Any

# 计划状态
PLAN_ACTIVE = "active"
PLAN_COMPLETED = "completed"
PLAN_STOPPED = "stopped"

# 步骤状态：skipped 表示计划提前结束时被放弃的剩余步骤，与 completed 区分；
# finish 时若只剩最后一步未完成，则视为正常收尾标为 completed，而非 skipped。
STEP_PENDING = "pending"
STEP_IN_PROGRESS = "in_progress"
STEP_COMPLETED = "completed"
STEP_SKIPPED = "skipped"

STEP_STATUSES = (STEP_PENDING, STEP_IN_PROGRESS, STEP_COMPLETED, STEP_SKIPPED)

# 计划步骤上限，防止模型把长清单一次性倒进来。
MAX_STEPS = 20

STEP_ICONS = {
    STEP_PENDING: "○",
    STEP_IN_PROGRESS: "▶",
    STEP_COMPLETED: "✓",
    STEP_SKIPPED: "–",
}

# 工具结果与 system prompt 共用同一份步骤文本格式；前端 PlanCard 按行解析，
# 改格式必须同步 src/components/ChatBubble.tsx 与 tests/test_plan.py。
STEP_LINE_TEMPLATE = "  {icon} [{id}] {name}"


def format_steps(steps: list[dict[str, Any]]) -> str:
    """按固定格式渲染步骤列表。"""
    lines = []
    for step in steps:
        icon = STEP_ICONS.get(step.get("status", STEP_PENDING), STEP_ICONS[STEP_PENDING])
        lines.append(STEP_LINE_TEMPLATE.format(
            icon=icon, id=step.get("id", ""), name=step.get("name", ""),
        ))
    return "\n".join(lines)


def is_all_completed(steps: list[dict[str, Any]]) -> bool:
    return bool(steps) and all(step.get("status") == STEP_COMPLETED for step in steps)
