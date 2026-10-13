"""工具基类：注册、schema 生成、执行"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from typing import Any, Callable

from ..logging_utils import get_logger


@dataclass
class ToolResult:
    text: str
    image_url: str | None = None

    def model_content(self) -> str | list[dict]:
        if not self.image_url:
            return self.text
        return [
            {"type": "text", "text": self.text},
            {"type": "image_url", "image_url": {"url": self.image_url}},
        ]


class ToolDef:
    def __init__(
        self,
        name: str,
        description: str,
        parameters: dict,
        handler: Callable[..., str | ToolResult],
    ):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.handler = handler

    def as_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """工具注册表"""

    def __init__(self):
        self._tools: dict[str, ToolDef] = {}
        self.logger = get_logger("selp_agent.tools.registry")

    def register(self, tool: ToolDef) -> None:
        self._tools[tool.name] = tool
        self.logger.info("注册工具: %s", tool.name)

    def as_openai_schemas(self) -> list[dict]:
        return [t.as_schema() for t in self._tools.values()]

    def subset(self, names: list[str]) -> "ToolRegistry":
        """返回仅包含指定工具的新注册表。"""
        new_registry = ToolRegistry()
        for name in names:
            tool = self._tools.get(name)
            if tool:
                new_registry._tools[name] = tool
        return new_registry

    def execute(self, name: str, context: dict[str, Any] | None = None, **kwargs: Any) -> str | ToolResult:
        tool = self._tools.get(name)
        if not tool:
            self.logger.warning("调用未知工具: %s", name)
            return f"未知工具: {name}"
        try:
            self.logger.info("执行工具: %s args=%s", name, json.dumps(kwargs, ensure_ascii=False))
            if context is not None and "context" in inspect.signature(tool.handler).parameters:
                return tool.handler(context=context, **kwargs)
            return tool.handler(**kwargs)
        except Exception as e:
            self.logger.exception("工具执行异常: %s", name)
            return f"工具执行错误: {e}"
