"""The small model interface consumed by the existing agent loop."""

from __future__ import annotations

from typing import Iterator, Protocol


DEFAULT_MAX_TOKENS = 24_576


def cached_prompt_tokens(usage) -> int | None:
    """Read OpenAI/DeepSeek cache usage without treating missing data as zero."""
    def field(value, name):
        return value.get(name) if isinstance(value, dict) else getattr(value, name, None)

    cached = field(field(usage, "prompt_tokens_details"), "cached_tokens")
    if cached is None:
        cached = field(usage, "prompt_cache_hit_tokens")
    return cached if isinstance(cached, int) and not isinstance(cached, bool) and cached >= 0 else None


class ModelProvider(Protocol):
    model: str
    max_tokens: int

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> Iterator[dict]: ...

    def complete_text(
        self,
        messages: list[dict],
        temperature: float = 0.2,
        max_tokens: int | None = None,
        response_format: dict | None = None,
    ) -> str: ...

    def cancel_current(self) -> None: ...
