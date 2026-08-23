"""call_agent 工具：调用探索型子 Agent。"""

from __future__ import annotations

from typing import Any

from ..agent.explore import run_explore_agent
from .base import ToolDef, ToolRegistry


def register_agent_tools(registry: ToolRegistry) -> None:
    """注册 call_agent 工具。"""

    def _call_agent(context: dict[str, Any], agent_type: str, task: str) -> str:
        if context.get("is_sub_agent"):
            return "错误：子 Agent 不能继续调用子 Agent"
        if agent_type != "explore":
            return f"不支持的 agent 类型: {agent_type}，目前仅支持 explore"
        if not task:
            return "错误：task 参数不能为空"

        on_event = context.get("on_event")
        cancelled = context.get("cancelled")
        llm = context.get("llm")
        tools = context.get("tools")
        memory = context.get("memory")
        session_id = context.get("session_id", "")

        if not llm:
            return "错误：LLM 未初始化"

        return run_explore_agent(
            task=task,
            llm=llm,
            tools=tools,
            memory=memory,
            session_id=session_id,
            on_event=on_event,
            cancelled=cancelled,
        )

    registry.register(ToolDef(
        name="call_agent",
        description=(
            "调用专业子 Agent 完成特定任务。目前支持 explore（探索型）："
            "用于快速检索和分析项目代码，返回结构化的分析报告。"
            "适合需要先了解项目结构、查找代码、理解架构后再执行的任务。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "agent_type": {
                    "type": "string",
                    "enum": ["explore"],
                    "description": "子 Agent 类型",
                },
                "task": {
                    "type": "string",
                    "description": "自然语言任务描述，告诉子 Agent 要探索什么",
                },
            },
            "required": ["agent_type", "task"],
        },
        handler=_call_agent,
    ))
