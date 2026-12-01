"""探索型子 Agent。"""

from __future__ import annotations

from typing import Any, Callable

from ..logging_utils import get_logger
from ..memory.sub_manager import SubMemory
from ..tools.base import ToolResult
from ..tools.status import CODE_CANCELLED, CODE_OK
from .loop import run_agent_sync

logger = get_logger("selp_agent.agent.explore")

EXPLORE_PROMPT = """\
你是项目探索 Agent。你的任务是为主 Agent 查明指定问题，并提供足以复核的证据。你只做本地项目探索，无联网能力，无法访问网页或在线文档。

规则：
- 只使用提供的只读工具（本地文件读取/搜索），不修改文件。
- 先明确要确认的行为、数值或原因；用 glob_files / grep_files 根据关键词定位候选文件，不盲目扩大检索范围，再有针对性地 read_file。
- 互不依赖的读取、搜索在同一轮一次全部发出，会并行执行；但注意不要盲目读取，以免不必要的token浪费。
- 只找文件位置时用 glob_files 或 grep_files(output_mode="files_with_matches")；确认实现时才用 content，按命中行读取必要范围，避免反复整文件读取。
- 任务要求的证据齐全就收口；不要额外全仓巡检，也不要只为增加把握重复同一搜索。
- 搜索命中只是线索。沿影响结论的入口、调用方、关键分支、配置和返回值继续阅读；范围以回答问题所需为准，避免无关探索。
- 每项关键发现标注文件路径和行号，并说明相关代码如何支持结论。不要仅凭名称、注释或单个片段推断实际行为。
- 区分已由代码确认的事实、需要运行验证的推断和未查明之处。工具失败或证据不足时如实报告，不补造结论。
- 最终输出：直接结论 → 关键证据 → 未确认事项（如有）。
"""

ALLOWED_TOOLS = ["read_file", "read_image", "list_files", "glob_files", "grep_files"]
def run_explore_agent(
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
) -> ToolResult:
    """运行探索型子 Agent，返回最终文本和执行状态。

    on_event: 主 Agent 的事件转发函数（接受 dict）。
    cancelled: 共享的取消标志。
    """
    sub_tools = tools.subset(ALLOWED_TOOLS)
    sub_memory = SubMemory(
        memory.store,
        project_context=getattr(memory, "project_context", None),
        parent_session_id=session_id,
        user_instructions=memory.file_store.read_instructions(),
    )
    if resume_session_id:
        row = memory.store.fetchone("SELECT * FROM sub_sessions WHERE id=? AND parent_session_id=? AND agent_type='explore' AND status='stopped'", (resume_session_id, session_id))
        if not row:
            return ToolResult.error("子任务已变化，无法继续", "AGENT_FAILED")
        sub_session_id = resume_session_id
        sub_memory.update_status(sub_session_id, "running")
    else:
        sub_session_id = sub_memory.create_session(parent_session_id=session_id, agent_type="explore")
        sub_memory.record_user_message(sub_session_id, task)
    result_buffer: list[str] = []
    failed = False

    def emit(event: dict) -> None:
        if on_event is not None:
            event["source"] = "sub_agent"
            event["agent_type"] = "explore"
            event["sub_session_id"] = sub_session_id
            on_event(event)

    # 通知前端子 Agent 开始
    emit({"type": "sub_agent_start", "agent_type": "explore", "sub_session_id": sub_session_id, "task": task})

    def make_callbacks() -> dict[str, Callable]:
        def on_error(error: str) -> None:
            nonlocal failed
            failed = True
            result_buffer.append(f"探索失败: {error}")

        def on_usage_detail(info: dict) -> None:
            # 子 Agent 用量单独成条：scene=sub_agent、owner_key=本实例、归父 run。
            if record_usage is None:
                return
            record_usage(
                info,
                scene="sub_agent",
                owner_key=sub_session_id,
                run_id=parent_run_id,
                push_sse=False,
                model_ref=getattr(llm, "model", None),
                extra={"kind": "explore"},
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
            tools=sub_tools,
            memory=sub_memory,
            session_id=sub_session_id,
            system_prompt=EXPLORE_PROMPT,
            user_input=("继续原来的探索任务，复用上面的已完成工具结果，只补齐未完成的工作。" if resume_session_id else ""),
            max_turns=None,
            callbacks=make_callbacks(),
            cancelled=cancelled,
            is_sub_agent=True,
        )
    except Exception as e:
        logger.exception("项目探索 Agent 执行异常")
        failed = True
        result_buffer.append(f"探索失败: {e}")

    sub_memory.live.close()
    stopped = bool(cancelled and cancelled["value"])
    status = "stopped" if stopped else "error" if failed or not result_buffer else "success"
    final_text = "探索已取消" if stopped else (result_buffer[-1] if result_buffer else "")
    sub_memory.update_status(sub_session_id, status)

    emit({
        "type": "sub_agent_end",
        "agent_type": "explore",
        "sub_session_id": sub_session_id,
        "status": status,
        "final_text": final_text,
    })

    return ToolResult(final_text or "探索未返回结果",
                      code=CODE_CANCELLED if stopped else "AGENT_FAILED" if status == "error" else CODE_OK)
