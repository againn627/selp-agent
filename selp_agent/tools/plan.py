"""plan 工具：创建和管理执行计划。"""

from __future__ import annotations

from typing import Any

from ..plan_format import (
    MAX_STEPS,
    STEP_SKIPPED,
    format_steps,
    is_all_completed,
)
from ..memory.plan_store import PlanStoreError
from .base import ToolDef, ToolRegistry, ToolResult


def register_plan_tools(registry: ToolRegistry) -> None:
    """注册 plan 工具。"""

    def _current(plan_store, session_id: str):
        plan = plan_store.get_current_plan(session_id)
        if not plan:
            return None, ToolResult.error("错误：当前无活跃计划，请先 plan(action=create)", "INVALID_ARGUMENT")
        return plan, None

    def _plan(
        context: dict[str, Any],
        action: str = "",
        plan_name: str = "",
        steps: list | None = None,
    ) -> str | ToolResult:
        session_id = context.get("session_id", "")
        plan_store = context.get("plan_store")
        if not plan_store:
            return ToolResult.error("错误：计划服务不可用", "EXECUTION_ERROR")

        action = str(action or "").strip().lower() if isinstance(action, str) else ""
        if not action:
            return ToolResult.error(
                "错误：缺少 action。可选 create（需 plan_name + steps）、"
                "update（只需 steps）、finish、stop；首次使用请传 action=create。",
                "INVALID_ARGUMENT",
            )

        try:
            if action == "create":
                plan = plan_store.create_plan(session_id, plan_name, steps or [])
                old_name = plan.get("stopped_plan_name", "")
                text = (
                    f"计划已创建: {plan['plan_id']}\n"
                    f"名称: {plan['plan_name']}\n"
                    f"步骤:\n{format_steps(plan['steps'])}"
                )
                if old_name:
                    text += f"\n说明：原计划「{old_name}」已自动标记为已停止。"
                if is_all_completed(plan["steps"]):
                    text += "\n说明：步骤创建时已全部完成，调用 plan(action=finish) 结束计划。"
                return text

            if action == "update":
                current, error = _current(plan_store, session_id)
                if error:
                    return error
                if not steps:
                    return ToolResult.error(
                        "错误：steps 不能为空。修改已有步骤写 {id, status}；新增步骤写 {name}", "INVALID_ARGUMENT"
                    )
                plan = plan_store.update_steps(current["plan_id"], steps)
                text = (
                    f"计划已更新: {plan['plan_name']}\n"
                    f"当前步骤:\n{format_steps(plan['steps'])}"
                )
                if plan.get("auto_finished"):
                    text += (
                        "\n计划已自动结束（步骤全部完成）。"
                        "如需继续追加或调整步骤，直接调用 plan(action=update) 会重新激活计划。"
                    )
                elif plan.get("reactivated"):
                    text += "\n说明：计划之前已结束，本次更新后已重新激活。"
                return text

            if action == "finish":
                current, error = _current(plan_store, session_id)
                if error:
                    return error
                plan = plan_store.finish_plan(current["plan_id"])
                plan_store.set_current_plan(session_id, None)
                text = f"计划已完成: {plan['plan_name']}\n步骤:\n{format_steps(plan['steps'])}"
                skipped = [s for s in plan["steps"] if s.get("status") == STEP_SKIPPED]
                if skipped:
                    names = "、".join(f"[{s['id']}] {s['name']}" for s in skipped)
                    text += f"\n未完成的步骤已标记为跳过：{names}"
                return text

            if action == "stop":
                current, error = _current(plan_store, session_id)
                if error:
                    return error
                plan = plan_store.stop_plan(current["plan_id"])
                plan_store.set_current_plan(session_id, None)
                return f"计划已停止: {plan['plan_name']}\n步骤:\n{format_steps(plan['steps'])}"

            return ToolResult.error(
                f"错误：未知 action: {action}，可选 create/update/finish/stop",
                "INVALID_ARGUMENT",
            )
        except PlanStoreError as exc:
            return ToolResult.error(f"错误：{exc}", "INVALID_ARGUMENT")
        except Exception as exc:  # 计划被并发删除等异常状态，不再落成裸 TypeError
            return ToolResult.error(f"错误：计划操作失败（{type(exc).__name__}）: {exc}", "EXECUTION_ERROR")

    registry.register(ToolDef(
        name="plan",
        description=(
            "创建和管理执行计划（单会话同时只有一个当前计划）。\n"
            "action 必填（每次调用都要写），取值：\n"
            "- create: 创建新计划，需 plan_name + steps；已有计划会被自动标记为已停止\n"
            "- update: 更新步骤。改已有步骤写 {\"id\":\"1\",\"status\":\"completed\"}，"
            "新增步骤写 {\"name\":\"新步骤\"}（不要写 id）；id 写错会报错并列出可用 id\n"
            "- finish: 结束计划。若只剩最后一步未完成，视为正常收尾标为 completed；"
            "若还剩多步未完成，则视为提前结束，其余步骤标记为 skipped\n"
            "- stop: 放弃计划\n"
            "注意：所有步骤标为 completed 后计划会自动结束；"
            "需要继续推进时直接调用 update 追加或调整步骤即可重新激活。\n"
            "steps 每项: {\"id\": \"可选\", \"name\": \"步骤名\", \"status\": \"pending|in_progress|completed|skipped\"}"
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "update", "finish", "stop"],
                    "description": "操作类型",
                },
                "plan_name": {
                    "type": "string",
                    "description": "计划名称（仅 create 需要）",
                },
                "steps": {
                    "type": "array",
                    "description": (
                        "步骤列表。create 时每项需 name；update 时改状态写 id，新增步骤写 name。"
                        f"计划较长时总分步骤控制在 {MAX_STEPS} 项以内"
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "步骤 ID；update 修改已有步骤时必填，新增步骤不要传"},
                            "name": {"type": "string", "description": "步骤名称"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed", "skipped"],
                                "description": "步骤状态",
                            },
                        },
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        handler=_plan,
    ))


__all__ = [
    "register_plan_tools",
]
