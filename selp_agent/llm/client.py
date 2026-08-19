"""LLM 客户端 — openai SDK 封装，支持流式 + 工具调用"""

import json
import threading

from openai import OpenAI

from ..logging_utils import get_logger


class LLMClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 20481,
    ):
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.client = OpenAI(api_key=api_key.strip(), base_url=base_url)
        self._stream_lock = threading.Lock()
        self._current_stream = None
        self._cancel_requested = False
        self.logger = get_logger("selp_agent.llm.client")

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
        )
        if tools:
            kwargs["tools"] = tools

        with self._stream_lock:
            self._cancel_requested = False

        stream = self.client.chat.completions.create(**kwargs)
        with self._stream_lock:
            self._current_stream = stream

        # 累积 tool_calls（流式模式下 delta 是增量）
        tool_calls_map: dict[int, dict] = {}

        try:
            for chunk in stream:
                with self._stream_lock:
                    if self._cancel_requested:
                        return

                delta = chunk.choices[0].delta if chunk.choices else None
                if not delta:
                    continue

                # 文本增量
                if delta.content:
                    yield {"type": "text_delta", "text": delta.content}

                # 思考增量
                think = getattr(delta, "reasoning_content", None) or getattr(
                    delta, "thinking", None
                )
                if think:
                    yield {"type": "thinking_delta", "text": think}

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
                    yield {"type": "finish", "reason": fin, "tool_calls": list(tool_calls_map.values())}
        except Exception:
            with self._stream_lock:
                if self._cancel_requested:
                    return
            self.logger.exception("模型调用异常")
            raise
        finally:
            try:
                stream.close()
            except Exception:
                pass
            with self._stream_lock:
                if self._current_stream is stream:
                    self._current_stream = None

    def complete_text(
        self,
        messages: list[dict],
        temperature: float = 0.2,
        max_tokens: int | None = 4000,
        response_format: dict | None = None,
    ) -> str:
        """非流式调用，适合做后处理和结构化分析。"""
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
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if response_format:
            kwargs["response_format"] = response_format
        response = self.client.chat.completions.create(**kwargs)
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
