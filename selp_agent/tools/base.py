"""工具基类：注册、schema 生成、执行"""

from __future__ import annotations

import inspect
from jsonschema import Draft202012Validator, ValidationError
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from ..logging_utils import get_logger
from .aliases import normalize_arguments


@dataclass
class ToolResult:
    text: str
    parts: list[dict] = field(default_factory=list)
    status: str = "ok"
    data: dict = field(default_factory=dict)

    @classmethod
    def error(cls, text: str, code: str = "TOOL_ERROR", **data: Any) -> ToolResult:
        return cls(text, status="error", data={"code": code, **data})

    def model_content(self) -> str | list[dict]:
        from ..llm.vision import render_content
        return render_content(self.text, self.parts)

    def payload(self) -> dict:
        return {"parts": self.parts, "status": self.status, "data": self.data}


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

    def execute(self, name: str, /, context: dict[str, Any] | None = None, **kwargs: Any) -> ToolResult:
        """工具名仅按位置传入，避免与工具自身的 name 参数冲突。"""
        tool = self._tools.get(name)
        if not tool:
            self.logger.warning("调用未知工具: %s", name)
            return ToolResult.error(f"未知工具: {name}", "UNKNOWN_TOOL")
        # 别名归一化必须先于 schema 校验，否则 limit/old_str 这类常见别称会被
        # additionalProperties 直接判为参数错误；未登记的键仍原样交给 schema。
        kwargs, normalize_error, notes = normalize_arguments(name, kwargs, context)
        if normalize_error:
            return ToolResult.error(f"工具参数错误: {normalize_error}", "INVALID_ARGUMENT", field="arguments")
        try:
            Draft202012Validator(tool.parameters).validate(kwargs)
            self.logger.info("执行工具: %s", name)
            if context is not None and "context" in inspect.signature(tool.handler).parameters:
                result = tool.handler(context=context, **kwargs)
            else:
                result = tool.handler(**kwargs)
            result = result if isinstance(result, ToolResult) else ToolResult(str(result))
            if notes and result.status == "ok":
                result.text = result.text + "\n" + "\n".join(notes)
            return result
        except ValidationError as e:
            location = "参数"
            for part in e.absolute_path:
                location += f"[{part}]" if isinstance(part, int) else f".{part}"
            hint = ""
            if name == "edit_file" and e.validator == "required" and ("path" in e.validator_value or "edits" in e.validator_value):
                hint = (
                    '；格式：{"path":"src/example.ts","edits":[{"old_string":"原文","new_string":"新文"}]}，'
                    "或在每一项 edits 内各自写 path。"
                )
            return ToolResult.error(f"工具参数错误（{location}）: {e.message}{hint}", "INVALID_ARGUMENT", field=location)
        except Exception as e:
            self.logger.error("工具执行异常: %s type=%s", name, type(e).__name__)
            return ToolResult.error(f"工具执行错误: {e}", "EXECUTION_ERROR")
