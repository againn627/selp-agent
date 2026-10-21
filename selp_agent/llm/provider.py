"""The small model interface consumed by the existing agent loop."""

from __future__ import annotations

from typing import Iterator, Protocol


DEFAULT_MAX_TOKENS = 24_576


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
