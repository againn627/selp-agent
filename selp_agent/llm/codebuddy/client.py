"""CodeBuddy streaming chat mapped to selp-agent's existing model events."""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Iterator

import httpx

from ...logging_utils import get_logger
from ..provider import DEFAULT_MAX_TOKENS, cached_prompt_tokens, completion_tokens as usage_completion_tokens
from .session import CodeBuddyError, IDE_USER_AGENT, SITES, session


# 读超时 300 秒：长思考 + 大批工具调用时模型可能很久才吐第一段，
# 但真的卡住时要能在界面看到具体是“读超时”而不是笼统的“连接失败”。
READ_TIMEOUT_SECONDS = 300
CONNECT_TIMEOUT_SECONDS = 20
HTTP_TIMEOUT = httpx.Timeout(READ_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)

# 长轮次里一次网络抖动不该废掉整轮工作：还没吐出任何内容时重试，
# 与 LLMClient 的“未产出即可重试”保持一致。
MAX_RETRIES = 2
RETRY_BACKOFF_SECONDS = 2.0


class _TransientError(CodeBuddyError):
    """传输层抖动（超时、连接中断、服务端 5xx）：尚未产出内容时可以重试。"""


def _events(response: httpx.Response) -> Iterator[str]:
    """Read SSE data records; an unfinished stream is never a successful reply."""
    data: list[str] = []
    done = False
    for line in response.iter_lines():
        if line == "":
            if data:
                payload = "\n".join(data)
                data.clear()
                yield payload
                if payload == "[DONE]":
                    done = True
                    break
            continue
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    if not done:
        raise CodeBuddyError("CodeBuddy 响应流未正常结束")


def _message_error(response: httpx.Response) -> CodeBuddyError:
    try:
        body = response.json()
    except ValueError:
        body = {}
    detail = body.get("displayMsg") if isinstance(body, dict) else None
    message = None
    if isinstance(detail, dict):
        message = detail.get("zh") or detail.get("en")
    if not message and isinstance(body, dict):
        nested = body.get("error")
        message = body.get("msg") or (nested.get("message") if isinstance(nested, dict) else None)
        if not message and isinstance(nested, dict):
            data = nested.get("data")
            message = data.get("msg") if isinstance(data, dict) else None
    if response.status_code in (401, 403):
        message = "CodeBuddy 登录已失效，请重新登录"
    if response.status_code == 429:
        message = "CodeBuddy 请求过于频繁，请稍后重试"
    return CodeBuddyError(str(message or f"CodeBuddy 请求失败（HTTP {response.status_code}）"))


class CodeBuddyClient:
    """Only a model provider: selp-agent still owns tools and its agent loop."""

    def __init__(
        self,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        reasoning_effort: str = "high",
    ) -> None:
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.temperature = temperature
        self.max_tokens = max_tokens
        self._stream_lock = threading.Lock()
        self._cancel_requested = False
        self._current_response: httpx.Response | None = None
        self.logger = get_logger("selp_agent.llm.codebuddy")

    def cancel_current(self) -> None:
        with self._stream_lock:
            self._cancel_requested = True
            response = self._current_response
        if response is not None:
            response.close()

    def _generate(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        temperature: float,
        max_tokens: int,
    ) -> Iterator[dict]:
        """网络抖动时重试；已经吐出内容就绝不重放，避免前端收到重复文本。"""
        for attempt in range(MAX_RETRIES + 1):
            produced = False
            try:
                for event in self._stream_once(messages, tools, temperature, max_tokens):
                    produced = True
                    yield event
                return
            except _TransientError as exc:
                with self._stream_lock:
                    if self._cancel_requested:
                        return
                if produced or attempt >= MAX_RETRIES:
                    # 对外仍是 CodeBuddyError，文案保持原样，界面照样显示根因。
                    raise CodeBuddyError(str(exc)) from exc
                delay = RETRY_BACKOFF_SECONDS * (2 ** attempt)
                self.logger.warning(
                    "CodeBuddy 请求失败，%.0f 秒后重试 (%s/%s): %s",
                    delay, attempt + 1, MAX_RETRIES, exc,
                )
                time.sleep(delay)
                with self._stream_lock:
                    if self._cancel_requested:
                        return

    def _stream_once(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        temperature: float,
        max_tokens: int,
    ) -> Iterator[dict]:
        identity = session.identity()
        headers = session._headers(identity)
        headers.update({
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": IDE_USER_AGENT,
            "X-Model-ID": self.model,
        })
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.reasoning_effort != "default":
            payload["reasoning_effort"] = self.reasoning_effort
        if tools:
            payload["tools"] = tools
        with self._stream_lock:
            self._cancel_requested = False
        tool_calls: dict[int, dict[str, Any]] = {}
        finish: str | None = None
        usage: int | None = None
        cached: int | None = None
        completion: int | None = None
        try:
            with httpx.Client(timeout=HTTP_TIMEOUT) as client:
                with client.stream(
                    "POST", f"{SITES[identity['site']]}/v2/chat/completions",
                    headers=headers, json=payload,
                ) as response:
                    if response.status_code >= 400:
                        response.read()
                        error = _message_error(response)
                        if response.status_code >= 500:
                            raise _TransientError(
                                f"CodeBuddy 服务异常（HTTP {response.status_code}）：{error}"
                            ) from error
                        raise error
                    with self._stream_lock:
                        self._current_response = response
                    for record in _events(response):
                        with self._stream_lock:
                            if self._cancel_requested:
                                return
                        if record == "[DONE]":
                            break
                        try:
                            chunk = json.loads(record)
                        except ValueError as exc:
                            raise CodeBuddyError("CodeBuddy 返回了无效流数据") from exc
                        if not isinstance(chunk, dict):
                            continue
                        raw_usage = chunk.get("usage")
                        if isinstance(raw_usage, dict) and isinstance(raw_usage.get("prompt_tokens"), int):
                            usage = raw_usage["prompt_tokens"]
                            cached = cached_prompt_tokens(raw_usage)
                            completion = usage_completion_tokens(raw_usage)
                        for choice in chunk.get("choices") or []:
                            if not isinstance(choice, dict):
                                continue
                            delta = choice.get("delta") or {}
                            if not isinstance(delta, dict):
                                continue
                            reasoning = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking")
                            if isinstance(reasoning, str) and reasoning:
                                yield {"type": "thinking_delta", "text": reasoning, "reasoning_content": True}
                            content = delta.get("content")
                            if isinstance(content, str) and content:
                                yield {"type": "text_delta", "text": content}
                            for call in delta.get("tool_calls") or []:
                                if not isinstance(call, dict):
                                    continue
                                idx = call.get("index")
                                if not isinstance(idx, int):
                                    continue
                                current = tool_calls.setdefault(idx, {
                                    "id": "", "type": "function", "function": {"name": "", "arguments": ""},
                                })
                                function = call.get("function") or {}
                                if not isinstance(function, dict):
                                    function = {}
                                if isinstance(call.get("id"), str) and call["id"]:
                                    current["id"] = call["id"]
                                if isinstance(function.get("name"), str) and function["name"]:
                                    if not current["function"]["name"]:
                                        yield {"type": "tool_call_start", "name": function["name"], "tool_call_id": current["id"]}
                                    current["function"]["name"] = function["name"]
                                if isinstance(function.get("arguments"), str):
                                    current["function"]["arguments"] += function["arguments"]
                            if isinstance(choice.get("finish_reason"), str):
                                finish = choice["finish_reason"]
            if usage is not None:
                yield {
                    "type": "usage", "prompt_tokens": usage,
                    "cached_tokens": cached, "completion_tokens": completion,
                }
            if finish is None:
                raise CodeBuddyError("CodeBuddy 未返回结束原因")
            if finish not in {"stop", "tool_calls", "length"}:
                raise CodeBuddyError(f"CodeBuddy 结束原因不受支持：{finish}")
            yield {"type": "finish", "reason": finish, "tool_calls": [tool_calls[i] for i in sorted(tool_calls)]}
        except httpx.TimeoutException as exc:
            with self._stream_lock:
                if self._cancel_requested:
                    return
            if isinstance(exc, httpx.ReadTimeout):
                raise _TransientError(
                    f"CodeBuddy 响应超时（等待 {READ_TIMEOUT_SECONDS} 秒未收到数据），请稍后重试"
                ) from exc
            raise _TransientError(
                f"CodeBuddy 连接超时（{CONNECT_TIMEOUT_SECONDS} 秒内未建立连接），请检查网络后重试"
            ) from exc
        except httpx.HTTPError as exc:
            with self._stream_lock:
                if self._cancel_requested:
                    return
            raise _TransientError(
                f"CodeBuddy 请求失败（{type(exc).__name__}），请检查网络后重试"
            ) from exc
        finally:
            with self._stream_lock:
                self._current_response = None

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> Iterator[dict]:
        yield from self._generate(messages, tools, self.temperature, self.max_tokens)

    def complete_text(
        self,
        messages: list[dict],
        temperature: float = 0.2,
        max_tokens: int | None = None,
        response_format: dict | None = None,
        on_usage=None,
    ) -> str:
        if response_format is not None:
            raise CodeBuddyError("CodeBuddy 提供方暂不支持指定 response_format")
        parts: list[str] = []
        for event in self._generate(messages, None, temperature, max_tokens or self.max_tokens):
            if event["type"] == "text_delta":
                parts.append(event["text"])
            elif event["type"] == "usage" and callable(on_usage):
                on_usage({
                    "prompt_tokens": event.get("prompt_tokens"),
                    "cached_tokens": event.get("cached_tokens"),
                    "completion_tokens": event.get("completion_tokens"),
                })
        return "".join(parts)
