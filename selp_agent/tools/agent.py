"""call_agent 工具：调用探索型子 Agent。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from .base import ToolDef, ToolRegistry, ToolResult


@dataclass(frozen=True)
class AgentType:
    execution: Literal["parallel", "serial"]
    run: Callable[..., ToolResult]


def _run_explore(**kwargs: Any) -> ToolResult:
    from ..agent.explore import run_explore_agent
    return run_explore_agent(**kwargs)


def _run_history(**kwargs: Any) -> ToolResult:
    from ..agent.history import run_history_agent
    return run_history_agent(**kwargs)


AGENT_TYPES = {
    "explore": AgentType("parallel", _run_explore),
    "history": AgentType("parallel", _run_history),
}


def runs_in_parallel(agent_type: str) -> bool:
    spec = AGENT_TYPES.get(agent_type)
    return spec is not None and spec.execution == "parallel"


def register_agent_tools(registry: ToolRegistry) -> None:
    """注册 call_agent 工具。"""

    def _call_agent(context: dict[str, Any], agent_type: str, task: str) -> ToolResult:
        if context.get("is_sub_agent"):
            return ToolResult.error("错误：子 Agent 不能继续调用子 Agent")
        spec = AGENT_TYPES.get(agent_type)
        if spec is None:
            return ToolResult.error(
                f"不支持的 agent 类型: {agent_type}，目前支持: {', '.join(AGENT_TYPES)}", "INVALID_ARGUMENT")
        if not task:
            return ToolResult.error("错误：task 参数不能为空", "INVALID_ARGUMENT")

        on_event = context.get("on_event")
        cancelled = context.get("cancelled")
        llm_factory = context.get("llm_factory")
        tools = context.get("tools")
        memory = context.get("memory")
        session_id = context.get("session_id", "")

        if not llm_factory:
            return ToolResult.error("错误：LLM 未初始化")

        llm = llm_factory()
        register_llm = context.get("register_sub_agent_llm")
        unregister_llm = context.get("unregister_sub_agent_llm")
        try:
            if register_llm:
                register_llm(llm)
            return spec.run(
                task=task,
                llm=llm,
                tools=tools,
                memory=memory,
                session_id=session_id,
                on_event=on_event,
                cancelled=cancelled,
                record_usage=context.get("_record_usage"),
                parent_run_id=context.get("_parent_run_id"),
                resume_session_id=context.get("resume_sub_session_id"),
            )
        finally:
            if unregister_llm:
                unregister_llm(llm)

    registry.register(ToolDef(
        name="call_agent",
        description=(
            "调用子 Agent 执行独立任务。agent_type 决定能力：explore 为只读代码探索（返回带行号的结论，仅本地项目探索、无联网能力），"
            "history 为跨会话历史汇总（读多会话原文、只返回归纳结论，适合宽泛归纳而非精确定位）。"
            "子 Agent 看不到当前会话上下文，且不能再调用其他 Agent。"
            "一次最多派发 3 个 call_agent：高度相关、需要互相参照的查询合并给同一个子 Agent（在 task 里一次列全），只有彼此独立、主题不同的任务才拆成多个；超出 3 个会报错，请按主题合并后重新安排。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "agent_type": {
                    "type": "string",
                    "enum": list(AGENT_TYPES),
                    "description": "子 Agent 类型",
                },
                "task": {
                    "type": "string",
                    "description": "自然语言任务描述，告诉子 Agent 要探索什么",
                },
            },
            "required": ["agent_type", "task"],
            "additionalProperties": False,
        },
        handler=_call_agent,
    ))
