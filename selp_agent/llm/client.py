"""LLM 客户端 — openai SDK 封装，支持流式 + 工具调用"""

import json
import threading
import time
from typing import Any

import openai
from openai import OpenAI

from ..logging_utils import get_logger
from .provider import DEFAULT_MAX_TOKENS, cached_prompt_tokens, completion_tokens as usage_completion_tokens


class LLMClient:
    MAX_RETRIES = 3
    RETRY_BACKOFF_SECONDS = 1.0

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        reasoning_effort: str = "high",
    ):
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.client = OpenAI(api_key=api_key.strip() or "not-needed", base_url=base_url)
        self._stream_lock = threading.Lock()
        self._current_stream = None
        self._cancel_requested = False
        self.logger = get_logger("selp_agent.llm.client")

    @staticmethod
    def _is_retryable_error(error: Exception) -> bool:
        """判断是否为可安全重试的请求/传输错误。"""
        if isinstance(error, (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError)):
            return True
        # 某些 SDK/HTTP 版本会把底层传输异常直接冒泡出来。
        retryable_names = {
            "ConnectError",
            "ConnectionError",
            "ReadError",
            "RemoteProtocolError",
            "TimeoutError",
            "TimeoutException",
            "WriteError",
        }
        current: BaseException | None = error
        while current is not None:
            if type(current).__name__ in retryable_names:
                return True
            current = current.__cause__ or current.__context__
        return False

    def _wait_before_retry(self, attempt: int, error: Exception, operation: str) -> None:
        retry_number = attempt + 1
        delay = self.RETRY_BACKOFF_SECONDS * (2 ** attempt)
        self.logger.warning(
            "%s失败，将在 %.1f 秒后重试 (%s/%s): %s",
            operation,
            delay,
            retry_number,
            self.MAX_RETRIES,
            error,
        )
        time.sleep(delay)

    def cancel_current(self):
        """关闭当前流式响应，尽快中断后续 token 输出。"""
        with self._stream_lock:
            self._cancel_requested = True
            stream = self._current_stream
        if stream is not None:
            stream.close()

    def chat(self, messages: list[dict], tools: list[dict] | None = None):
        """同步流式调用，yield 事件 dict"""
        self.logger.info(
            "发起模型请求: model=%s messages=%s tools=%s",
            self.model,
            len(messages),
            len(tools or []),
        )
        kwargs = dict(
            model=self.model,
            messages=messages,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            stream=True,
            stream_options={"include_usage": True},
        )
        if self.reasoning_effort != "default":
            kwargs["extra_body"] = self._reasoning_body()
        if tools:
            kwargs["tools"] = tools

        with self._stream_lock:
            self._cancel_requested = False

        for attempt in range(self.MAX_RETRIES + 1):
            with self._stream_lock:
                if self._cancel_requested:
                    return
            stream = None
            emitted_event = False
            usage_reported = False
            pending_finish: dict | None = None
            # 累积 tool_calls（流式模式下 delta 是增量）
            tool_calls_map: dict[int, dict] = {}
            try:
                stream = self.client.chat.completions.create(**kwargs)
                with self._stream_lock:
                    self._current_stream = stream

                for chunk in stream:
                    with self._stream_lock:
                        if self._cancel_requested:
                            return

                    usage = getattr(chunk, "usage", None)
                    if isinstance(usage, dict):
                        prompt_tokens = usage.get("prompt_tokens")
                    else:
                        prompt_tokens = getattr(usage, "prompt_tokens", None) if usage else None
                    if prompt_tokens is not None:
                        usage_reported = True
                        self.logger.info(
                            "模型返回 prompt token usage: model=%s tokens=%s",
                            self.model,
                            prompt_tokens,
                        )
                        cached = cached_prompt_tokens(usage)
                        completion = usage_completion_tokens(usage)
                        self.logger.info(
                            "模型用量: prompt_tokens=%s cached_tokens=%s completion_tokens=%s",
                            prompt_tokens, cached, completion,
                        )
                        yield {
                            "type": "usage",
                            "prompt_tokens": int(prompt_tokens),
                            "cached_tokens": cached,
                            "completion_tokens": completion,
                        }

                    delta = chunk.choices[0].delta if chunk.choices else None
                    if not delta:
                        continue

                    # 文本增量
                    if delta.content:
                        emitted_event = True
                        yield {"type": "text_delta", "text": delta.content}

                    # 思考增量
                    reasoning_content = getattr(delta, "reasoning_content", None)
                    think = reasoning_content or getattr(delta, "thinking", None) or getattr(delta, "reasoning", None)
                    if think:
                        emitted_event = True
                        yield {
                            "type": "thinking_delta",
                            "text": think,
                            "reasoning_content": reasoning_content is not None,
                        }

                    # 工具调用增量
                    if delta.tool_calls:
                        for tc_delta in delta.tool_calls:
                            idx = tc_delta.index
                            is_new = idx not in tool_calls_map
                            if is_new:
                                tool_calls_map[idx] = {
                                    "id": tc_delta.id or "",
                                    "type": getattr(tc_delta, "type", None) or "function",
                                    "function": {"name": "", "arguments": ""},
                                }
                                # 首次检测到该 tool_call 时通知前端，让用户知道模型开始准备工具参数
                                if tc_delta.function and tc_delta.function.name:
                                    emitted_event = True
                                    yield {
                                        "type": "tool_call_start",
                                        "name": tc_delta.function.name,
                                        "tool_call_id": tc_delta.id or "",
                                    }
                            entry = tool_calls_map[idx]
                            if tc_delta.id:
                                entry["id"] = tc_delta.id
                            if getattr(tc_delta, "type", None):
                                entry["type"] = tc_delta.type
                            if tc_delta.function:
                                if tc_delta.function.name:
                                    entry["function"]["name"] += tc_delta.function.name
                                if tc_delta.function.arguments:
                                    entry["function"]["arguments"] += tc_delta.function.arguments

                    # finish_reason
                    fin = chunk.choices[0].finish_reason
                    if fin:
                        self.logger.info("模型返回 finish_reason=%s", fin)
                        emitted_event = True
                        # usage chunk 通常在 finish chunk 之后返回，延迟 finish 事件，
                        # 让上层先收到实际 prompt token 数。
                        pending_finish = {
                            "type": "finish",
                            "reason": fin,
                            "tool_calls": list(tool_calls_map.values()),
                        }
                if pending_finish is not None:
                    yield pending_finish
                if not usage_reported:
                    self.logger.warning(
                        "模型未返回 prompt token usage，将使用本地上下文估算: model=%s",
                        self.model,
                    )
                return
            except Exception as error:
                with self._stream_lock:
                    if self._cancel_requested:
                        return
                # 部分 OpenAI 兼容服务不支持 stream_options，降级后继续使用流式响应。
                if "stream_options" in kwargs and isinstance(error, openai.BadRequestError):
                    kwargs.pop("stream_options", None)
                    continue
                can_retry = (
                    not emitted_event
                    and attempt < self.MAX_RETRIES
                    and self._is_retryable_error(error)
                )
                if can_retry:
                    self._wait_before_retry(attempt, error, "流式模型调用")
                    continue
                self.logger.exception("模型调用异常")
                raise
            finally:
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                    with self._stream_lock:
                        if self._current_stream is stream:
                            self._current_stream = None

    def _reasoning_body(self) -> dict:
        if "deepseek" in self.model.lower() or "deepseek" in str(self.client.base_url).lower():
            if self.reasoning_effort in ("none", "off"):
                return {"thinking": {"type": "disabled"}}
            return {"thinking": {"type": "enabled"}, "reasoning_effort": self.reasoning_effort}
        return {"reasoning_effort": self.reasoning_effort}

    def complete_text(
        self,
        messages: list[dict],
        temperature: float = 0.2,
        max_tokens: int | None = None,
        response_format: dict | None = None,
        on_usage: Any = None,
    ) -> str:
        """非流式调用，适合做后处理和结构化分析。on_usage 回调用途量统计。"""
        self.logger.info(
            "发起非流式请求: model=%s messages=%s response_format=%s",
            self.model,
            len(messages),
            bool(response_format),
        )
        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if self.reasoning_effort != "default":
            kwargs["extra_body"] = self._reasoning_body()
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if response_format:
            kwargs["response_format"] = response_format
        for attempt in range(self.MAX_RETRIES + 1):
            try:
                response = self.client.chat.completions.create(**kwargs)
                break
            except Exception as error:
                if attempt >= self.MAX_RETRIES or not self._is_retryable_error(error):
                    self.logger.exception("非流式模型调用异常")
                    raise
                self._wait_before_retry(attempt, error, "非流式模型调用")
        if callable(on_usage):
            try:
                usage = getattr(response, "usage", None)
                prompt = getattr(usage, "prompt_tokens", None) if usage is not None else None
                cached = cached_prompt_tokens(usage)
                completion = usage_completion_tokens(usage)
                if isinstance(prompt, int) and prompt > 0:
                    on_usage({
                        "prompt_tokens": prompt,
                        "cached_tokens": cached,
                        "completion_tokens": completion,
                    })
            except Exception:
                self.logger.exception("解析非流式用量失败")
        message = response.choices[0].message if response.choices else None
        if not message:
            return ""

        content = message.content
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict):
                    text = item.get("text")
                    if text:
                        parts.append(text)
                else:
                    text = getattr(item, "text", None)
                    if text:
                        parts.append(text)
            return "".join(parts)
        if content is None:
            return ""
        return json.dumps(content, ensure_ascii=False)
