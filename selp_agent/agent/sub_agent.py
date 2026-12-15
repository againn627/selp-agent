"""Shared execution lifecycle for reusable read-only agents."""
from __future__ import annotations

import uuid
from typing import Callable

from ..logging_utils import get_logger
from ..memory.sub_manager import SubMemory
from ..tools.context_docs import register_session_docs
from ..tools.base import ToolResult
from ..tools.status import CODE_CANCELLED, CODE_OK
from .loop import run_agent_sync

logger = get_logger("selp_agent.agent.sub_agent")

def run_sub_agent(
    task: str,
    llm,
    tools,
    memory,
    session_id: str,
    on_event: Callable[[dict], None] | None = None,
    cancelled: dict[str, bool] | None = None,
    record_usage: Callable | None = None,
    parent_run_id: str | None = None,
    resume_session_id: str | None = None,
    agent_id: str | None = None,
    name: str | None = None,
    parent_tool_call_id: str | None = None,
    *, agent_type: str, system_prompt: str,
) -> ToolResult:
    """运行或续接只读子 Agent，返回 ID、最终文本和执行状态。

    on_event: 主 Agent 的事件转发函数（接受 dict）。
    cancelled: 共享的取消标志。
    """
    parent_tool_call_id = parent_tool_call_id or uuid.uuid4().hex
    sub_memory = SubMemory(
        memory.store,
        project_context=getattr(memory, "project_context", None),
        parent_session_id=session_id,
        user_instructions=memory.file_store.read_instructions(),
    )
    sub_memory.compact_threshold = memory.compact_threshold
    sub_memory.keep_tokens = memory.keep_tokens
    sub_memory.run_id = parent_run_id
    sub_memory.parent_tool_call_id = parent_tool_call_id
    sub_memory.tool_registry = tools
    try:
        sub_session_id = sub_memory.begin_call(
            session_id, agent_type, task, parent_tool_call_id,
            agent_id=resume_session_id or agent_id, resume=bool(resume_session_id),
            name=name,
        )
    except ValueError as exc:
        return ToolResult.error(str(exc), "INVALID_ARGUMENT")
    register_session_docs(tools, sub_memory, sub_session_id)
    agent_name = sub_memory.get_session_info(sub_session_id)["name"]
    result_buffer: list[str] = []
    failed = False

    def emit(event: dict) -> None:
        if on_event is not None:
            event["source"] = "sub_agent"
            event["agent_type"] = agent_type
            event["sub_session_id"] = sub_session_id
            try:
                on_event(event)
            except Exception:
                logger.exception("转发子 Agent 事件失败")

    # 通知前端子 Agent 开始
    emit({"type": "sub_agent_start", "agent_type": agent_type, "sub_session_id": sub_session_id,
          "name": agent_name, "task": task})

    def make_callbacks() -> dict[str, Callable]:
        def on_error(error: str) -> None:
            nonlocal failed
            failed = True
            result_buffer.append(f"子任务失败: {error}")

        def on_usage_detail(info: dict) -> None:
            # Each invocation has its own usage entry, even when an agent is reused.
            if record_usage is None:
                return
            record_usage(
                info,
                scene="sub_agent",
                owner_key=f"{sub_session_id}:{parent_tool_call_id}",
                run_id=parent_run_id,
                push_sse=False,
                model_ref=getattr(llm, "model", None),
                extra={"kind": agent_type, "agent_id": sub_session_id, "tool_call_id": parent_tool_call_id},
            )

        return {
            "usage_detail": on_usage_detail,
            "_raw": emit,
            "thinking_start": lambda: emit({"type": "thinking_start"}),
            "thinking_delta": lambda text: emit({"type": "thinking_delta", "text": text}),
            "thinking_end": lambda: emit({"type": "thinking_end"}),
            "text_start": lambda: emit({"type": "text_start"}),
            "text_delta": lambda text: emit({"type": "text_delta", "text": text}),
            "text_end": lambda: emit({"type": "text_end"}),
            "tool_call_start": lambda name, tcid: emit({"type": "tool_call_start", "name": name, "tool_call_id": tcid}),
            "tool_call": lambda name, args, tcid: emit({"type": "tool_call", "name": name, "args_json": args, "tool_call_id": tcid}),
            "tool_result": lambda name, result, tcid, code, attachments: emit(
                {"type": "tool_result", "name": name, "result": result, "tool_call_id": tcid,
                 "code": code, "attachments": attachments}),
            "finished": lambda text: result_buffer.append(text),
            "error": on_error,
        }

    try:
        run_agent_sync(
            llm=llm,
            tools=tools,
            memory=sub_memory,
            session_id=sub_session_id,
            system_prompt=system_prompt,
            user_input=("继续原来的任务，复用已有结果，只补齐未完成的工作。" if resume_session_id else ""),
            max_turns=None,
            callbacks=make_callbacks(),
            cancelled=cancelled,
            is_sub_agent=True,
        )
    except Exception as e:
        logger.exception("子 Agent 执行异常")
        failed = True
        result_buffer.append(f"子任务失败: {e}")

    sub_memory.live.close()
    stopped = bool(cancelled and cancelled["value"])
    status = "stopped" if stopped else "error" if failed or not result_buffer else "success"
    final_text = "子任务已取消" if stopped else (result_buffer[-1] if result_buffer else "")
    sub_memory.finish_call(sub_session_id, parent_tool_call_id, status)

    emit({
        "type": "sub_agent_end",
        "agent_type": agent_type,
        "sub_session_id": sub_session_id,
        "status": status,
        "final_text": final_text,
    })

    return ToolResult(f"agent_id: {sub_session_id}\nname: {agent_name}\n\n" + (final_text or "未返回结果"),
                      code=CODE_CANCELLED if stopped else "AGENT_FAILED" if status == "error" else CODE_OK)
