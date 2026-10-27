"""Extension discovery never changes the model's function definitions."""
from __future__ import annotations

import json
from jsonschema import Draft202012Validator
from .tools.aliases import normalize_extension_arguments
from .tools.base import ToolDef, ToolResult


class ExtensionRegistry:
    def __init__(self):
        self.extensions: dict[str, dict] = {}

    def register(self, name: str, description: str, tools: list[ToolDef], available=lambda: True):
        self.extensions[name] = {"description": description, "tools": {tool.name: tool for tool in tools}, "available": available}

    def describe(self, extension: str = "", tools: list[str] | None = None, context=None):
        if (context or {}).get("is_sub_agent"):
            raise ValueError("探索 Agent 无权使用扩展")
        if not extension:
            result = {"extensions": [{"name": name, "description": item["description"], "available": item["available"]()} for name, item in sorted(self.extensions.items())]}
        else:
            item = self.extensions.get(extension)
            if not item:
                raise ValueError("扩展不存在")
            names = tools if tools is not None else list(item["tools"])
            result = {"extension": extension, "available": item["available"](), "tools": [{"name": name, "description": item["tools"][name].description, "inputSchema": item["tools"][name].parameters} for name in names]}
        return ToolResult(json.dumps(result, ensure_ascii=False))

    def call(self, extension: str, tool: str, arguments: dict, context=None):
        if (context or {}).get("is_sub_agent"):
            raise ValueError("探索 Agent 无权使用扩展")
        item = self.extensions.get(extension)
        target = item["tools"].get(tool) if item else None
        if not target:
            return ToolResult("扩展或工具不存在，请通过 extension_tools 查询。", status="error", data={"code": "UNKNOWN_TOOL"})
        # 扩展工具与普通工具是两套校验入口，归一化必须在这里也做一次，
        # 否则浏览器工具的兼容处理（如 tabs 缺省 action）永远不会生效。
        arguments, normalize_error, _notes = normalize_extension_arguments(extension, tool, arguments, context)
        if normalize_error:
            return ToolResult(normalize_error, status="error", data={"code": "INVALID_ARGUMENT", "field": "arguments"})
        errors = sorted(Draft202012Validator(target.parameters).iter_errors(arguments), key=lambda e: str(list(e.path)))
        if errors:
            error = errors[0]
            return ToolResult(error.message, status="error", data={"code": "INVALID_ARGUMENT", "field": ".".join(map(str, error.path))})
        result = target.handler(context=context, **arguments)
        result = result if isinstance(result, ToolResult) else ToolResult(str(result))
        result.data["operation"] = f"{extension}.{tool}"
        return result

    def register_tools(self, registry):
        registry.register(ToolDef("extension_tools", (
            "查询扩展及其可用状态。无参数列出扩展；指定 extension 返回工具名称、说明和 inputSchema；tools 可限定查询的工具名称。"
            "查询不会执行扩展操作，也不会新增可直接调用的函数；执行操作须使用 extension_call。"
        ),
            {"type": "object", "properties": {"extension": {"type": "string"}, "tools": {"type": "array", "items": {"type": "string"}}}, "additionalProperties": False}, self.describe))
        registry.register(ToolDef("extension_call", (
            "按 extension_tools 查询得到的定义执行扩展工具。提供 extension、tool 和 arguments，arguments 须符合该工具的 inputSchema。"
            "扩展或工具不存在时重新查询；参数校验失败时按返回的错误和字段修正参数后再调用。结果由对应扩展工具返回。"
        ),
            {"type": "object", "properties": {"extension": {"type": "string"}, "tool": {"type": "string"}, "arguments": {"type": "object"}}, "required": ["extension", "tool", "arguments"], "additionalProperties": False}, self.call))
