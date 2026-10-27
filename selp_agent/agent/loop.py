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
  finished(final_text: str)
  error(err: str)
"""

import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from ..logging_utils import get_logger
from ..llm.provider import ModelProvider
from ..tools.base import ToolRegistry, ToolResult
from ..tools.agent import runs_in_parallel


# 安全上限，防止异常情况下无限循环
class _StopLoop(Exception):
    """内部哨兵：正常结束循环"""
    pass


_MEMORY_MARKER = re.compile(r"\[\[memory-used:([^\]]*)\]\]\s*$")
_ANY_MEMORY_MARKER = re.compile(r"\[\[memory-used:[^\]]*\]\]")
_MEMORY_MARKER_PREFIX = "[[memory-used:"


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

    return f"执行异常 ({name}): {e}"


def _emit(cb: Callable | None, *args):
    """安全触发回调，忽略 None 和异常。"""
    if cb is None:
        return
    try:
        cb(*args)
    except Exception:
        get_logger("selp_agent.agent.loop").exception("回调执行异常")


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
) -> str:
    """同步执行 ReAct 循环（在当前线程跑，用于 threading.Thread 包装或测试）。

    返回最终助手文本；过程中通过 callbacks 推送增量事件。
    """
    cb = callbacks or {}
    logger = get_logger("selp_agent.agent.loop")
    if cancelled is None:
        cancelled = {"value": False}

    messages: list[dict] = []

    try:
        memory.on_compact_start = lambda: _emit(cb.get("compact_start"))
        memory.on_compact_end = lambda: _emit(cb.get("compact_end"))

        messages = memory.build_prompt_messages(
            session_id=session_id,
            system_prompt=system_prompt,
            user_input=user_input,
            llm=llm,
        )
    except Exception as e:
        logger.exception("上下文构建失败")
        _emit(cb.get("error"), _format_error(e))
        return ""

    final_text = ""
    try:
        turn = 0
        while max_turns is None or turn < max_turns:
            turn += 1
            if cancelled["value"]:
                return final_text
            logger.info("Agent 开始新一轮执行: turn=%s", turn)
            try:
                # 工具调用批次全部完成后、下一次模型请求前再检查压缩。
                # 这样不会打断流式思考，也能确保所有 tool_result 都已进入上下文。
                if turn > 1 and not is_sub_agent:
                    check_and_compact = getattr(memory, "check_and_compact_sync", None)
                    if callable(check_and_compact) and check_and_compact(
                        session_id,
                        llm,
                        system_prompt=system_prompt,
                    ):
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
                turn_final = _execute_turn(
                    llm, tools, memory, session_id, messages, cb, cancelled, logger,
                    is_sub_agent, llm_factory, register_sub_agent_llm, unregister_sub_agent_llm,
                )
                if turn_final is not None:
                    final_text = turn_final
                    break
            except _StopLoop:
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
) -> str | None:
    """执行单轮。返回 None = 继续下一轮，返回 str = 最终文本结束。"""
    thinking_started = False
    text_started = False
    text_buffer: list[str] = []
    thinking_buffer: list[str] = []
    reasoning_content_buffer: list[str] = []
    marker_pending = ""
    emitted_text = ""
    used_event_ids: list[str] = []

    def _stream_text(chunk: str) -> None:
        """Hold only a possible trailing citation marker out of the SSE stream."""
        nonlocal marker_pending, emitted_text
        if not getattr(memory, "automatic_memory", False):
            emitted_text += chunk
            _emit(cb.get("text_delta"), chunk)
            return
        marker_pending += chunk
        marker_at = marker_pending.find(_MEMORY_MARKER_PREFIX)
        if marker_at >= 0:
            safe = marker_pending[:marker_at]
            marker_pending = marker_pending[marker_at:]
        else:
            hold = 0
            for size in range(1, min(len(marker_pending), len(_MEMORY_MARKER_PREFIX) - 1) + 1):
                if marker_pending.endswith(_MEMORY_MARKER_PREFIX[:size]):
                    hold = size
            safe = marker_pending[:-hold] if hold else marker_pending
            marker_pending = marker_pending[-hold:] if hold else ""
        if safe:
            emitted_text += safe
            _emit(cb.get("text_delta"), safe)

    def _finish_text(raw: str, count_use: bool = False) -> str:
        nonlocal marker_pending, emitted_text, used_event_ids
        automatic_memory = getattr(memory, "automatic_memory", False)
        cleaned = _ANY_MEMORY_MARKER.sub("", raw) if automatic_memory else raw
        if automatic_memory:
            unfinished = cleaned.find(_MEMORY_MARKER_PREFIX)
            if unfinished >= 0:
                cleaned = cleaned[:unfinished]
        if count_use and automatic_memory:
            match = _MEMORY_MARKER.search(raw)
            if match:
                available = getattr(memory, "available_event_ids", set())
                used = [event_id.strip().lower() for event_id in match.group(1).split(",")]
                valid = list(dict.fromkeys(event_id for event_id in used if event_id in available))
                if valid and getattr(memory, "events", None):
                    used_event_ids = valid
                    if raw_cb := cb.get("_raw"):
                        raw_cb({"type": "memory_used", "event_ids": valid})
                    try:
                        memory.events.record_use(valid)
                    except Exception:
                        logger.exception("记录事件记忆引用失败")
        remainder = cleaned[len(emitted_text):]
        if remainder:
            _emit(cb.get("text_delta"), remainder)
        marker_pending = ""
        emitted_text = ""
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
                if used_event_ids:
                    memory.record_assistant_message(session_id, text, payload={"event_ids": used_event_ids})
                else:
                    memory.record_assistant_message(session_id, text)
            except Exception:
                logger.exception("持久化 assistant 消息失败")

    for event in llm.chat(
        messages=messages,
        tools=tools.as_openai_schemas(),
    ):
        if cancelled["value"]:
            return None

        etype = event["type"]

        if etype == "usage":
            prompt_tokens = event.get("prompt_tokens")
            if isinstance(prompt_tokens, int) and prompt_tokens > 0:
                recorder = getattr(memory, "record_prompt_tokens", None)
                if callable(recorder):
                    recorder(prompt_tokens)
                _emit(cb.get("usage"), prompt_tokens, event.get("cached_tokens"))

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
            text_buffer.append(event["text"])
            _stream_text(event["text"])

        elif etype == "tool_call_start":
            _emit(cb.get("tool_call_start"), event["name"], event.get("tool_call_id", ""))

        elif etype == "finish":
            if thinking_started:
                _emit(cb.get("thinking_end"))
                thinking_started = False

            reason = event["reason"]
            tool_calls = event.get("tool_calls", [])

            if reason == "length":
                final = "".join(text_buffer)
                final = _finish_text(final)
                _persist_thinking()
                _persist_assistant(final)
                if text_started:
                    _emit(cb.get("text_end"))
                limit = getattr(llm, "max_tokens", None)
                limit_text = str(limit) if limit else "当前设置"
                _emit(
                    cb.get("error"),
                    f"模型输出达到 Max Tokens 上限（{limit_text}），本轮内容可能未完成。"
                    "请提高 Max Tokens，或将任务拆分后重试。",
                )
                raise _StopLoop

            if reason == "tool_calls" and tool_calls:
                full_text = "".join(text_buffer)
                full_text = _finish_text(full_text)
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

                # 先记录整批调用，再记录结果，保证历史上下文仍是一组完整的工具调用。
                prepared: list[dict[str, Any]] = []
                for tc in tool_calls:
                    function = tc["function"]
                    name = function["name"]
                    tool_call_id = tc["id"]
                    args = json.loads(function["arguments"] or "{}")
                    args_json = json.dumps(args, ensure_ascii=False)
                    logger.info("Agent 准备执行工具: name=%s tool_call_id=%s", name, tool_call_id)
                    _emit(cb.get("tool_call"), name, args_json, tool_call_id)
                    try:
                        memory.record_tool_call(session_id, name, args, tool_call_id=tool_call_id)
                    except Exception:
                        logger.exception("持久化 tool_call 失败")
                    prepared.append({
                        "name": name, "id": tool_call_id, "args": args,
                        "error": tool_call_argument_errors.get(tool_call_id, ""),
                        "parallel": bool(
                            not is_sub_agent and llm_factory and name == "call_agent"
                            and runs_in_parallel(str(args.get("agent_type", "")))
                        ),
                    })

                def execute_tool(call: dict[str, Any]) -> tuple[ToolResult, str | None]:
                    name, tool_call_id, args = call["name"], call["id"], call["args"]
                    sub_session_id: str | None = None
                    if call["error"]:
                        return ToolResult.error(call["error"], "INVALID_ARGUMENT"), None
                    if cancelled["value"]:
                        return ToolResult("任务已取消", status="cancelled"), None
                    try:
                        tool_context: dict[str, Any] = {
                            "session_id": session_id,
                            "tool_call_id": tool_call_id,
                            "on_event": cb.get("_raw"),
                            "cancelled": cancelled,
                            "plan_store": memory.store.plans,
                            "is_sub_agent": is_sub_agent,
                            "change_recorder": getattr(memory, "change_recorder", None),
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
                                "register_sub_agent_llm": register_sub_agent_llm,
                                "unregister_sub_agent_llm": unregister_sub_agent_llm,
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
                    payload = result.payload()
                    if payload and (raw_cb := cb.get("_raw")):
                        raw_cb({"type": "tool_payload", "tool_call_id": tool_call_id, "payload": payload})
                    _emit(cb.get("tool_result"), name, raw_result, tool_call_id)
                    try:
                        result_kwargs: dict[str, Any] = {"tool_call_id": tool_call_id, "payload": payload}
                        if name == "call_agent" and sub_session_id:
                            result_kwargs["sub_session_id"] = sub_session_id
                        memory.record_tool_result(session_id, name, raw_result, **result_kwargs)
                    except Exception:
                        logger.exception("持久化 tool_result 失败")
                    messages.append({
                        "role": "tool", "tool_call_id": tool_call_id,
                        "content": ToolResult(display_result, parts=result.parts).model_content(),
                    })

                # 相邻的只读探索 Agent 并行；其他工具是顺序屏障。
                with ThreadPoolExecutor(max_workers=3, thread_name_prefix="explore-agent") as pool:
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
                final = "".join(text_buffer)
                final = _finish_text(final, count_use=True)
                if text_started:
                    _emit(cb.get("text_end"))
                # 持久化 thinking + 最终 assistant 文本到 DB
                _persist_thinking()
                _persist_assistant(final)
                logger.info("Agent 执行结束: final_length=%s", len(final))
                _emit(cb.get("finished"), final)
                raise _StopLoop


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
            )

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
) -> AgentRunner:
    """创建并启动 Agent 线程（向后兼容的命名）。"""
    runner = AgentRunner(
        llm, tools, memory, session_id, system_prompt, user_input, max_turns, callbacks,
        llm_factory,
    )
    runner.start()
    return runner
