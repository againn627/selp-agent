"""ReAct 主循环 — callback + threading.Thread 驱动

事件回调列表（callbacks 参数传入，每个 key 对应一个 Callable）：
  thinking_start()
  thinking_delta(text: str)
  thinking_end()
  text_start()
  text_delta(text: str)
  text_end()
  tool_call_start(name: str, tool_call_id: str)
  tool_call(name: str, args_json: str, tool_call_id: str)
  tool_result(name: str, result: str, tool_call_id: str)
  compact_start()
  compact_end()
  usage(prompt_tokens: int, cached_tokens: int | None)
  usage_detail(info: dict)  # {prompt_tokens, cached_tokens, completion_tokens}
  finished(final_text: str)
  error(err: str)
"""

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from ..logging_utils import get_logger
from ..llm.provider import DEFAULT_MAX_TOKENS, ModelProvider
from ..llm.vision import render_content
from ..timefmt import with_timestamp
from ..memory.citation import MemoryCitationStream, citation_ids, existing_event_ids
from ..tools.base import ToolRegistry, ToolResult
from ..tools.status import CODE_CANCELLED
from ..tools.agent import runs_in_parallel
from .supplement import (
    REASON_COMPLETED,
    WAIT_ABORT,
    SupplementInbox,
    format_supplement_text,
)

# 无副作用、可并发执行的只读工具。写文件、改代码、提计划等有顺序或副作用，
# 必须保持顺序屏障。run_shell 不在这里：命令能否并行取决于命令本身（可能是 install、
# 也可能是只读查询），由模型在调用上标 mode=parallel 声明，未标则独占。
# 主 Agent 和子 Agent 一视同仁：explore 本来就是只读查询，它的多个读取工具同样并行。
PARALLEL_READ_TOOLS = frozenset({
    "read_file",
    "read_image",
    "read_skill",
    "list_files",
    "glob_files",
    "grep_files",
    "history_search",
    "read_conversation_turns",
    "read_call_records",
    "web_fetch",
})


# 安全上限，防止异常情况下无限循环
MAX_OUTPUT_RECOVERIES = 2


class _StopLoop(Exception):
    """内部哨兵：正常结束循环"""
    def __init__(self, text: str = ""):
        super().__init__(text)
        self.text = text


class _OutputLimit(Exception):
    def __init__(self, text: str, tool_call_truncated: bool):
        super().__init__("模型输出达到上限")
        self.text = text
        self.tool_call_truncated = tool_call_truncated


def _format_error(e: Exception) -> str:
    """把异常翻译为用户友好的中文提示。"""
    name = type(e).__name__
    module = getattr(type(e), "__module__", "")
    full_name = f"{module}.{name}" if module else name

    if "APIConnectionError" in name:
        return "网络连接失败，请检查网络后重试。"
    if "APITimeoutError" in name:
        return "请求超时，请稍后重试。"
    if "AuthenticationError" in name:
        return "API Key 无效或已过期，请检查模型配置。"
    if "RateLimitError" in name:
        return "请求过于频繁，请稍后再试。"
    if "BadRequestError" in name:
        return f"请求参数错误: {e}"
    if "APIStatusError" in name:
        return f"API 服务异常: {e}"
    if "InternalServerError" in name:
        return "API 服务器内部错误，请稍后重试。"
    if "CodeBuddyError" in name:
        # CodeBuddy 客户端已在异常里写清根因（读超时、登录失效、HTTP 码等），
        # 这里原样透出，不要退化成统一的“连接失败”。
        detail = str(e).strip()
        return detail or "CodeBuddy 请求失败，请稍后重试。"

    return f"执行异常 ({name}): {e}"


def _emit(cb: Callable | None, *args):
    """安全触发回调，忽略 None 和异常。"""
    if cb is None:
        return
    try:
        cb(*args)
    except Exception:
        get_logger("selp_agent.agent.loop").exception("回调执行异常")


def _wait_for_user(tools: ToolRegistry, session_id: str, cancelled: dict) -> bool:
    wait = tools.wait_for_user
    return wait(session_id, cancelled) if wait else not cancelled.get("value", False)


def _supplement_messages(items: list[dict]) -> list[dict]:
    """把已交付的补充转成模型消息；内容与 build_context 的渲染保持一致。"""
    return [
        {
            "role": "user",
            "content": with_timestamp(
                render_content(format_supplement_text(item["text"]), item.get("attachments"), user_upload=True),
                item.get("created_at"),
            ),
        }
        for item in items
    ]


def _has_pending_supplement(supplements: SupplementInbox | None) -> bool:
    return supplements is not None and supplements.has_pending()


def run_agent_sync(
    llm: ModelProvider,
    tools: ToolRegistry,
    memory: Any,
    session_id: str,
    system_prompt: str,
    user_input: str,
    max_turns: int | None = None,
    callbacks: dict[str, Callable] | None = None,
    cancelled: dict[str, bool] | None = None,
    is_sub_agent: bool = False,
    llm_factory: Callable[[], ModelProvider] | None = None,
    register_sub_agent_llm: Callable[[ModelProvider], None] | None = None,
    unregister_sub_agent_llm: Callable[[ModelProvider], None] | None = None,
    supplements: SupplementInbox | None = None,
) -> str:
    """同步执行 ReAct 循环（在当前线程跑，用于 threading.Thread 包装或测试）。

    返回最终助手文本；过程中通过 callbacks 推送增量事件。
    """
    cb = callbacks or {}
    if hasattr(memory, "live"):
        cb = memory.live.callbacks(session_id, cb)
    logger = get_logger("selp_agent.agent.loop")
    if cancelled is None:
        cancelled = {"value": False}

    limit = getattr(llm, "max_tokens", DEFAULT_MAX_TOKENS)
    system_prompt += f"\n单次输出上限为 {limit} tokens（含工具参数）。请留足余量，长内容分批输出或分批写入。"
    output_prefixes: list[str] = []
    finished_callback = cb.get("finished")
    cb = {**cb, "finished": lambda text: _emit(finished_callback, "".join(output_prefixes) + text)}
    output_recoveries = 0
    recovery_hint: str | None = None
    messages: list[dict] = []

    try:
        if cancelled.get("value"):
            return ""
        if not is_sub_agent and getattr(memory, "attempt_no", 1) > 1:
            from .resume import resume_children
            resume_children(memory, tools, session_id, cb, cancelled, llm_factory,
                            register_sub_agent_llm, unregister_sub_agent_llm)
            if cancelled.get("value"):
                return ""
            system_prompt += ("\n这是同一任务停止或失败后的继续执行。复用已有工具结果，不重复已完成步骤。"
                              "被中断的命令不代表回滚：重新执行写入或其他有副作用的操作前，先检查实际结果。")
        memory.on_compact_start = lambda: _emit(cb.get("compact_start"))
        memory.on_compact_end = lambda: _emit(cb.get("compact_end"))

        messages = memory.build_prompt_messages(
            session_id=session_id,
            system_prompt=system_prompt,
            user_input=user_input,
            llm=llm,
        )
    except Exception as e:
        if cancelled.get("value"):
            return ""
        logger.exception("上下文构建失败")
        _emit(cb.get("error"), _format_error(e))
        return ""

    final_text = ""
    try:
        turn = 0
        while max_turns is None or turn < max_turns:
            turn += 1
            if not _wait_for_user(tools, session_id, cancelled):
                return final_text
            try:
                # 用户补充必须在压缩之前交付：先落库，压缩重建时才能带上它。
                delivered = supplements.deliver() if _has_pending_supplement(supplements) else []
                logger.info("Agent 开始新一轮执行: turn=%s supplements=%s", turn, len(delivered))
                compacted = False
                # 工具调用批次全部完成后、下一次模型请求前再检查压缩。
                # 这样不会打断流式思考，也能确保所有 tool_result 都已进入上下文。
                # 注意：这是“每个 ReAct turn 一次”，不是“每个用户轮次一次”；同一轮内因切点
                # 无法越过本轮起点而多次放弃是正常的，压缩会在用户发下一条消息时自然发生。
                if turn > 1 and not is_sub_agent:
                    check_and_compact = getattr(memory, "check_and_compact_sync", None)
                    if callable(check_and_compact) and check_and_compact(
                        session_id,
                        llm,
                        system_prompt=system_prompt,
                    ):
                        compacted = True
                        # 压缩后从数据库重建上下文时，历史 thinking 会被省略；
                        # 但本轮刚完成的 tool_call 仍需要临时回传 reasoning_content。
                        current_reasoning = next(
                            (
                                message.get("reasoning_content")
                                for message in reversed(messages)
                                if message.get("role") == "assistant"
                                and message.get("tool_calls")
                                and message.get("reasoning_content")
                            ),
                            None,
                        )
                        messages = memory.build_prompt_messages(
                            session_id=session_id,
                            system_prompt=system_prompt,
                            user_input="",
                            llm=llm,
                        )
                        if current_reasoning:
                            for message in reversed(messages):
                                if message.get("role") == "assistant" and message.get("tool_calls"):
                                    message["reasoning_content"] = current_reasoning
                                    break
                if delivered and not compacted:
                    messages.extend(_supplement_messages(delivered))
                if recovery_hint:
                    messages.append({"role": "user", "content": recovery_hint})
                    recovery_hint = None
                turn_final = _execute_turn(
                    llm, tools, memory, session_id, messages, cb, cancelled, logger,
                    is_sub_agent, llm_factory, register_sub_agent_llm, unregister_sub_agent_llm,
                    supplements=supplements,
                )
                if turn_final is not None:
                    final_text = "".join(output_prefixes) + turn_final
                    break
                # A completed tool batch makes preceding prose progress text,
                # rather than a prefix of the eventual final answer.
                output_prefixes.clear()
            except _OutputLimit as truncated:
                if cancelled.get("value"):
                    return final_text
                if output_recoveries >= MAX_OUTPUT_RECOVERIES or (max_turns is not None and turn >= max_turns):
                    _emit(cb.get("error"), f"模型输出仍达到 Max Tokens 上限（{limit}），已停止自动恢复。请减少单次输出后重试。")
                    return ""
                output_recoveries += 1
                if truncated.text:
                    messages.append({"role": "assistant", "content": truncated.text})
                if truncated.tool_call_truncated:
                    output_prefixes.clear()
                    recovery_hint = "上一轮输出超限，截断的工具调用未执行。请缩小每次工具参数，分批写入，保留已完成操作。"
                else:
                    output_prefixes.append(truncated.text)
                    recovery_hint = "上一轮输出超限。请从已输出内容之后继续，不重复已有内容；长内容分批输出或分批写入。"
                logger.info("输出超限，自动恢复: session_id=%s attempt=%s/%s", session_id, output_recoveries, MAX_OUTPUT_RECOVERIES)
            except _StopLoop as stopped:
                final_text = "".join(output_prefixes) + stopped.text
                break
            except Exception as e:
                if cancelled["value"]:
                    return final_text
                logger.exception("Agent 第 %s 轮执行异常", turn)
                _emit(cb.get("error"), _format_error(e))
                return final_text
        if max_turns is not None and turn >= max_turns and not final_text:
            final_text = "[已达到最大轮次限制]"
            _emit(cb.get("finished"), final_text)
    except BaseException:
        logger.exception("Agent 收到不可恢复异常")
        raise

    return final_text


def _execute_turn(
    llm: ModelProvider,
    tools: ToolRegistry,
    memory: Any,
    session_id: str,
    messages: list[dict],
    cb: dict[str, Callable],
    cancelled: dict[str, bool],
    logger,
    is_sub_agent: bool = False,
    llm_factory: Callable[[], ModelProvider] | None = None,
    register_sub_agent_llm: Callable[[ModelProvider], None] | None = None,
    unregister_sub_agent_llm: Callable[[ModelProvider], None] | None = None,
    supplements: SupplementInbox | None = None,
) -> str | None:
    """执行单轮。返回 None = 继续下一轮，返回 str = 最终文本结束。"""
    thinking_started = False
    text_started = False
    thinking_buffer: list[str] = []
    reasoning_content_buffer: list[str] = []
    emitted_text = ""
    used_event_ids: list[str] = []
    automatic_memory = getattr(memory, "automatic_memory", False)
    citation_stream = MemoryCitationStream()

    def _stream_text(chunk: str) -> None:
        """只把可见文本推给 SSE，引用标记（含跨分片的半个标记）扣住。"""
        nonlocal emitted_text, citation_stream
        if not automatic_memory:
            emitted_text += chunk
            _emit(cb.get("text_delta"), chunk)
            return
        visible = citation_stream.push(chunk)
        if visible:
            emitted_text += visible
            _emit(cb.get("text_delta"), visible)

    def _finish_text() -> str:
        """用同一个解析结果完成清理和计数；返回可持久化的可见文本。

        每条 assistant 消息都单独解析：中间轮写了引用块也按实际引用计数。
        """
        nonlocal emitted_text, used_event_ids, citation_stream
        used_event_ids = []
        if not automatic_memory:
            text = emitted_text
            emitted_text = ""
            return text
        tail = citation_stream.flush()
        if tail:
            emitted_text += tail
            _emit(cb.get("text_delta"), tail)
        cleaned = emitted_text.rstrip() if citation_stream.blocks else emitted_text
        cited = citation_ids(citation_stream.blocks)
        if cited:
            valid = existing_event_ids(getattr(memory, "events", None), cited)
            if valid:
                used_event_ids = valid
                if raw_cb := cb.get("_raw"):
                    raw_cb({"type": "memory_used", "event_ids": valid})
                try:
                    memory.events.record_use(valid)
                    logger.info("记录事件记忆引用: session_id=%s event_ids=%s", session_id, ",".join(valid))
                except Exception:
                    logger.exception("记录事件记忆引用失败")
        emitted_text = ""
        citation_stream = MemoryCitationStream()
        return cleaned

    def _persist_thinking() -> None:
        if thinking_buffer:
            try:
                memory.record_thinking(session_id, "".join(thinking_buffer))
            except Exception:
                logger.exception("持久化 thinking 失败")

    def _persist_assistant(text: str) -> None:
        if text:
            try:
                memory.record_assistant_message(session_id, text, event_ids=used_event_ids or None)
            except Exception:
                logger.exception("持久化 assistant 消息失败")

    if not _wait_for_user(tools, session_id, cancelled):
        raise _StopLoop()
    events = llm.chat(
        messages=messages,
        tools=tools.as_openai_schemas(),
    )
    for event in events:
        if not _wait_for_user(tools, session_id, cancelled):
            return None

        etype = event["type"]

        # 补充消息在流式输出、工具执行期间一律不检查：正在做的事做完，
        # 回到主循环的下一轮请求前再交付，符合“当前步骤执行完即可”。
        if etype == "usage":
            prompt_tokens = event.get("prompt_tokens")
            if isinstance(prompt_tokens, int) and prompt_tokens > 0:
                recorder = getattr(memory, "record_prompt_tokens", None)
                if callable(recorder):
                    recorder(prompt_tokens)
                _emit(cb.get("usage"), prompt_tokens, event.get("cached_tokens"))
                # 完整用量信息单独派发，供用量账本记账（不影响旧 usage 调用方）。
                _emit(cb.get("usage_detail"), {
                    "prompt_tokens": prompt_tokens,
                    "cached_tokens": event.get("cached_tokens"),
                    "completion_tokens": event.get("completion_tokens"),
                })

        elif etype == "thinking_delta":
            if not thinking_started:
                _emit(cb.get("thinking_start"))
                thinking_started = True
            thinking_buffer.append(event["text"])
            if event.get("reasoning_content"):
                reasoning_content_buffer.append(event["text"])
            _emit(cb.get("thinking_delta"), event["text"])

        elif etype == "text_delta":
            if not text_started:
                if thinking_started:
                    _emit(cb.get("thinking_end"))
                    thinking_started = False
                _emit(cb.get("text_start"))
                text_started = True
            _stream_text(event["text"])

        elif etype == "tool_call_start":
            # 不在流式阶段逐个推 tool_call_start：那时模型还在吐参数，一条条冒出来
            # 会让界面看着像“不停在起新工具”。整批参数到齐后，在 prepared 阶段
            # 按顺序一次性推送，前端把同一批工具同时建立气泡，再依次执行。
            continue

        elif etype == "finish":
            if thinking_started:
                _emit(cb.get("thinking_end"))
                thinking_started = False

            reason = event["reason"]
            tool_calls = event.get("tool_calls", [])

            if reason == "length":
                final = _finish_text()
                _persist_thinking()
                _persist_assistant(final)
                if text_started:
                    _emit(cb.get("text_end"))
                # Truncated arguments never enter the executable tool batch.
                raise _OutputLimit(final, bool(tool_calls))

            if reason == "tool_calls" and tool_calls:
                full_text = _finish_text()
                # 持久化 thinking + assistant 文本到 DB（顺序：thinking → assistant → tool_call → tool_result）
                _persist_thinking()
                _persist_assistant(full_text)
                normalized_tool_calls: list[dict[str, Any]] = []
                tool_call_argument_errors: dict[str, str] = {}
                for raw_tc in tool_calls:
                    generated_id = f"invalid_tool_call_{uuid.uuid4().hex}"
                    if not isinstance(raw_tc, dict):
                        logger.error(
                            "模型返回了无效工具调用对象: tool_call_id=%s value=%r",
                            generated_id,
                            raw_tc,
                        )
                        normalized_tool_calls.append({
                            "id": generated_id,
                            "type": "function",
                            "function": {
                                "name": "unknown_tool",
                                "arguments": "{}",
                            },
                        })
                        continue
                    function = raw_tc.get("function")
                    if not isinstance(function, dict):
                        logger.error(
                            "模型返回了无效工具函数: tool_call_id=%s value=%r",
                            generated_id,
                            function,
                        )
                        function = {}
                    tool_call_id = str(raw_tc.get("id") or generated_id)
                    raw_arguments = function.get("arguments", "{}")
                    try:
                        parsed_arguments = (
                            json.loads(raw_arguments or "{}")
                            if isinstance(raw_arguments, str)
                            else raw_arguments
                        )
                        if not isinstance(parsed_arguments, dict):
                            raise ValueError("工具参数必须是 JSON 对象")
                        normalized_arguments = json.dumps(parsed_arguments, ensure_ascii=False)
                    except Exception as exc:
                        logger.exception(
                            "工具参数解析失败: name=%s tool_call_id=%s arguments=%r",
                            function.get("name") or "unknown_tool",
                            tool_call_id,
                            raw_arguments,
                        )
                        normalized_arguments = "{}"
                        tool_call_argument_errors[tool_call_id] = (
                            f"工具参数解析失败（{type(exc).__name__}）: {exc}"
                        )
                    normalized_tool_calls.append({
                        "id": tool_call_id,
                        "type": raw_tc.get("type") or "function",
                        "function": {
                            "name": str(function.get("name") or "unknown_tool"),
                            "arguments": normalized_arguments,
                        },
                    })
                tool_calls = normalized_tool_calls
                assistant_message = {
                    "role": "assistant",
                    "content": full_text,
                    "tool_calls": tool_calls,
                }
                # DeepSeek 思考模式要求在带 tool_calls 的 assistant 消息中
                # 回传本轮流式响应的 reasoning_content。
                reasoning_content = "".join(reasoning_content_buffer)
                if reasoning_content:
                    assistant_message["reasoning_content"] = reasoning_content
                messages.append(assistant_message)

                # 工具批次是串行边界：暂停时在这里等，已开跑的批次整批执行完，
                # 下一批不再开始；恢复、提交补充或任务收口都会唤醒。
                # 必须挡在推送和落库之前：否则暂停期间前端已经冒出整批“运行中”
                # 的工具气泡，实际却在等用户，看起来像工具还在跑。
                if supplements is not None and supplements.wait_batch(cancelled) == WAIT_ABORT:
                    return None

                # 先记录整批调用，再记录结果，保证历史上下文仍是一组完整的工具调用。
                # 同一批工具的 tool_call_start 先全推完，再推 tool_call：前端一次收齐，
                # 整批一起出现，不会看着像在陆续冒新工具。
                prepared: list[dict[str, Any]] = []
                for tc in tool_calls:
                    function = tc["function"]
                    name = function["name"]
                    tool_call_id = tc["id"]
                    args = json.loads(function["arguments"] or "{}")
                    logger.info("Agent 准备执行工具: name=%s tool_call_id=%s", name, tool_call_id)
                    _emit(cb.get("tool_call_start"), name, tool_call_id)
                    prepared.append({
                        "name": name, "id": tool_call_id, "args": args,
                        "error": tool_call_argument_errors.get(tool_call_id, ""),
                        "parallel": (
                            # run_shell 能否并行取决于命令本身：由模型在调用上标 mode。
                            # 不标就是串行，模型拿不准时退回安全的一侧。
                            name == "run_shell" and args.get("mode") == "parallel"
                        ) or bool(
                            not is_sub_agent and llm_factory and name == "call_agent"
                            and runs_in_parallel(str(args.get("agent_type", "")))
                        ) or (name in PARALLEL_READ_TOOLS),
                    })
                for call in prepared:
                    _emit(
                        cb.get("tool_call"), call["name"],
                        json.dumps(call["args"], ensure_ascii=False), call["id"],
                    )
                    try:
                        memory.record_tool_call(
                            session_id, call["name"], call["args"], tool_call_id=call["id"],
                        )
                    except Exception:
                        logger.exception("持久化 tool_call 失败")

                def execute_tool(call: dict[str, Any]) -> tuple[ToolResult, str | None]:
                    name, tool_call_id, args = call["name"], call["id"], call["args"]
                    sub_session_id: str | None = None
                    if call["error"]:
                        return ToolResult.error(call["error"], "INVALID_ARGUMENT"), None
                    if not _wait_for_user(tools, session_id, cancelled):
                        return ToolResult("任务已取消", code=CODE_CANCELLED), None
                    try:
                        tool_context: dict[str, Any] = {
                            "session_id": session_id,
                            "tool_call_id": tool_call_id,
                            "on_event": cb.get("_raw"),
                            "cancelled": cancelled,
                            "register_sub_agent_llm": register_sub_agent_llm,
                            "unregister_sub_agent_llm": unregister_sub_agent_llm,
                            "plan_store": memory.store.plans,
                            "is_sub_agent": is_sub_agent,
                            "change_recorder": getattr(memory, "change_recorder", None),
                            # 子 Agent 用量：单独记账到 sub_agent 场景，归属父 run。
                            "_record_usage": cb.get("_record_usage"),
                            "_parent_run_id": cb.get("_parent_run_id"),
                        }
                        project = getattr(memory, "project_context", None)
                        if project is not None:
                            tool_context["project"] = project
                        if name == "call_agent":
                            raw_cb = cb.get("_raw")

                            def on_sub_event(event: dict) -> None:
                                nonlocal sub_session_id
                                if event.get("type") == "sub_agent_start":
                                    sub_session_id = event.get("sub_session_id")
                                event["parent_tool_call_id"] = tool_call_id
                                if raw_cb:
                                    raw_cb(event)

                            tool_context.update({
                                "on_event": on_sub_event,
                                "llm_factory": llm_factory,
                                "tools": tools,
                                "memory": memory,
                            })
                        return tools.execute(name, context=tool_context, **args), sub_session_id
                    except Exception as exc:
                        logger.exception("工具调用异常，转为 tool_result: name=%s tool_call_id=%s", name, tool_call_id)
                        return ToolResult.error(f"工具执行失败（{type(exc).__name__}）: {exc}", "EXECUTION_ERROR"), sub_session_id

                def record_result(call: dict[str, Any], outcome: tuple[ToolResult, str | None]) -> None:
                    result, sub_session_id = outcome
                    name, tool_call_id = call["name"], call["id"]
                    raw_result = result.text
                    try:
                        display_result = memory.format_large_tool_result(session_id, tool_call_id, raw_result)
                    except Exception:
                        logger.exception("工具结果格式化失败，使用原始结果: name=%s tool_call_id=%s", name, tool_call_id)
                        display_result = raw_result
                    logger.info("Agent 工具执行完成: name=%s tool_call_id=%s", name, tool_call_id)
                    _emit(cb.get("tool_result"), name, raw_result, tool_call_id, result.code, result.attachments)
                    try:
                        result_kwargs: dict[str, Any] = {
                            "tool_call_id": tool_call_id,
                            "code": result.code,
                            "attachments": result.attachments,
                        }
                        if name == "call_agent" and sub_session_id:
                            result_kwargs["sub_session_id"] = sub_session_id
                        memory.record_tool_result(session_id, name, raw_result, **result_kwargs)
                    except Exception:
                        logger.exception("持久化 tool_result 失败")
                    messages.append({
                        "role": "tool", "tool_call_id": tool_call_id,
                        "content": result.model_content() if display_result == raw_result
                        else ToolResult(display_result, attachments=result.attachments).model_content(),
                    })

                # 相邻的只读工具、只读探索 Agent 和标记了 mode=parallel 的命令并行；
                # 其余工具（含未标 mode 的命令、写文件、改代码）仍是顺序屏障。
                # max_workers 要跟得上模型一批发出的工具数，否则一批 6 条命令只能 4 并发。
                with ThreadPoolExecutor(max_workers=10, thread_name_prefix="tool-parallel") as pool:
                    pending = []
                    for call in prepared:
                        if call["parallel"]:
                            pending.append((call, pool.submit(execute_tool, call)))
                            continue
                        for child_call, future in pending:
                            record_result(child_call, future.result())
                        pending.clear()
                        record_result(call, execute_tool(call))
                    for child_call, future in pending:
                        record_result(child_call, future.result())
                if text_started:
                    _emit(cb.get("text_end"))
                return None  # 继续下一轮

            else:
                # 模型已经进入最终答复：不再接受补充，未交付的补充直接丢弃
                # 并告知前端（“任务已完成，补充未生效”），任务正常结束。
                if supplements is not None and supplements.has_pending():
                    supplements.discard_pending(REASON_COMPLETED)
                final = _finish_text()
                if text_started:
                    _emit(cb.get("text_end"))
                # 持久化 thinking + 最终 assistant 文本到 DB
                _persist_thinking()
                _persist_assistant(final)
                logger.info("Agent 执行结束: final_length=%s", len(final))
                _emit(cb.get("finished"), final)
                raise _StopLoop(final)

    return None


class AgentRunner:
    """threading.Thread 包装的 Agent 执行器，支持取消。"""

    def __init__(
        self,
        llm: ModelProvider,
        tools: ToolRegistry,
        memory: Any,
        session_id: str,
        system_prompt: str,
        user_input: str,
        max_turns: int | None = None,
        callbacks: dict[str, Callable] | None = None,
        llm_factory: Callable[[], ModelProvider] | None = None,
        supplements: SupplementInbox | None = None,
    ):
        self.llm = llm
        self.tools = tools
        self.memory = memory
        self.session_id = session_id
        self.system_prompt = system_prompt
        self.user_input = user_input
        self.max_turns = max_turns
        self.callbacks = callbacks or {}
        self.llm_factory = llm_factory
        self.supplements = supplements
        self._thread: threading.Thread | None = None
        self._cancelled = {"value": False}
        self._child_llms: set[ModelProvider] = set()
        self._child_lock = threading.Lock()
        self.logger = get_logger("selp_agent.agent.loop")

    def _register_child_llm(self, llm: ModelProvider) -> None:
        with self._child_lock:
            self._child_llms.add(llm)
            cancelled = self._cancelled["value"]
        if cancelled:
            try:
                llm.cancel_current()
            except Exception:
                self.logger.exception("取消子 Agent 模型请求失败")

    def _unregister_child_llm(self, llm: ModelProvider) -> None:
        with self._child_lock:
            self._child_llms.discard(llm)

    def start(self) -> None:
        def _target():
            try:
                run_agent_sync(
                    llm=self.llm,
                    tools=self.tools,
                    memory=self.memory,
                    session_id=self.session_id,
                    system_prompt=self.system_prompt,
                    user_input=self.user_input,
                    max_turns=self.max_turns,
                    callbacks=self.callbacks,
                    cancelled=self._cancelled,
                    llm_factory=self.llm_factory,
                    register_sub_agent_llm=self._register_child_llm,
                    unregister_sub_agent_llm=self._unregister_child_llm,
                    supplements=self.supplements,
                )
            finally:
                if hasattr(self.memory, "live"):
                    self.memory.live.close()

        self._thread = threading.Thread(target=_target, daemon=True)
        self._thread.start()

    def cancel(self, timeout: float = 2.0) -> None:
        with self._child_lock:
            self._cancelled["value"] = True
            llms = [self.llm, *self._child_llms]
        for llm in llms:
            try:
                llm.cancel_current()
            except Exception:
                self.logger.exception("取消模型请求失败")
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def is_cancelled(self) -> bool:
        return self._cancelled["value"]


def run_agent_in_thread(
    llm: ModelProvider,
    tools: ToolRegistry,
    memory: Any,
    session_id: str,
    system_prompt: str,
    user_input: str,
    max_turns: int | None = None,
    callbacks: dict[str, Callable] | None = None,
    llm_factory: Callable[[], ModelProvider] | None = None,
    supplements: SupplementInbox | None = None,
) -> AgentRunner:
    """创建并启动 Agent 线程（向后兼容的命名）。"""
    runner = AgentRunner(
        llm, tools, memory, session_id, system_prompt, user_input, max_turns, callbacks,
        llm_factory, supplements,
    )
    runner.start()
    return runner
