"""The small model interface consumed by the existing agent loop."""

from __future__ import annotations

from typing import Callable, Iterator, Protocol


DEFAULT_MAX_TOKENS = 24_576


def catalog_window(model: dict) -> int | None:
    for key in ("context_window", "context_length", "contextWindow", "contextLength", "maxContextTokens"):
        value = model.get(key)
        if type(value) is int and value > 0:
            return value
    return None


def _usage_field(value, name):
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def _nonneg_int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def cached_prompt_tokens(usage) -> int | None:
    """Read OpenAI/DeepSeek cache usage without treating missing data as zero."""
    cached = _usage_field(_usage_field(usage, "prompt_tokens_details"), "cached_tokens")
    if cached is None:
        cached = _usage_field(usage, "prompt_cache_hit_tokens")
    return _nonneg_int(cached)


def completion_tokens(usage) -> int | None:
    """输出 token；缺失返回 None（不当作 0，便于上层区分未知）。"""
    return _nonneg_int(_usage_field(usage, "completion_tokens"))


class ModelProvider(Protocol):
    model: str
    max_tokens: int
    context_window: int | None

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> Iterator[dict]: ...

    def complete_text(
        self,
        messages: list[dict],
        temperature: float = 0.2,
        max_tokens: int | None = None,
        response_format: dict | None = None,
        on_usage: Callable[[dict], None] | None = None,
    ) -> str: ...

    def cancel_current(self) -> None: ...
