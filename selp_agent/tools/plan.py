"""plan 工具：创建和管理执行计划。"""

from __future__ import annotations

import json
from typing import Any

from .base import ToolDef, ToolRegistry, ToolResult


def register_plan_tools(registry: ToolRegistry) -> None:
    """注册 plan 工具。"""

    def _plan(context: dict[str, Any], action: str, plan_name: str = "", steps: list | None = None) -> str | ToolResult:
        session_id = context.get("session_id", "")
        plan_store = context.get("plan_store")
        if not plan_store:
            return ToolResult.error("错误：计划服务不可用")

        if action == "create":
            if not plan_name:
                return ToolResult.error("错误：plan_name 不能为空")
            if not steps:
                return ToolResult.error("错误：steps 不能为空")
            plan = plan_store.create_plan(session_id, plan_name, steps)
            return f"计划已创建: {plan['plan_id']}\n名称: {plan_name}\n步骤数: {len(plan['steps'])}"

        elif action == "update":
            current = plan_store.get_current_plan(session_id)
            if not current:
                return ToolResult.error("错误：当前无活跃计划，请先 create")
            if not steps:
                return ToolResult.error("错误：steps 不能为空")
            plan = plan_store.update_steps(current["plan_id"], steps)
            return f"计划已更新: {plan['plan_name']}\n当前步骤:\n" + _format_steps(plan["steps"])

        elif action == "finish":
            current = plan_store.get_current_plan(session_id)
            if not current:
                return ToolResult.error("错误：当前无活跃计划")
            plan = plan_store.finish_plan(current["plan_id"])
            plan_store.set_current_plan(session_id, None)
            return f"计划已完成: {plan['plan_name']}"

        elif action == "stop":
            current = plan_store.get_current_plan(session_id)
            if not current:
                return ToolResult.error("错误：当前无活跃计划")
            plan = plan_store.stop_plan(current["plan_id"])
            plan_store.set_current_plan(session_id, None)
            return f"计划已停止: {plan['plan_name']}"

        return ToolResult.error(f"错误：未知 action: {action}")

    registry.register(ToolDef(
        name="plan",
        description=(
            "创建和管理执行计划。\n"
            "action 可选：\n"
            "- create: 创建新计划（需 plan_name + steps）\n"
            "- update: 更新步骤状态（需 steps，每项含 id + status）\n"
            "- finish: 完成当前计划\n"
            "- stop: 停止当前计划\n"
            "steps 格式: [{\"name\": \"步骤名\", \"status\": \"pending|in_progress|completed\"}]"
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
                    "description": "步骤列表",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "步骤 ID（update 时必填）"},
                            "name": {"type": "string", "description": "步骤名称"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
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


def _format_steps(steps: list[dict]) -> str:
    icons = {"pending": "○", "in_progress": "▶", "completed": "✓"}
    lines = []
    for s in steps:
        icon = icons.get(s.get("status", "pending"), "○")
        lines.append(f"  {icon} [{s.get('id', '')}] {s.get('name', '')}")
    return "\n".join(lines)
