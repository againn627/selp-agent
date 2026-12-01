"""长期记忆和历史工具结果查询工具。"""

from __future__ import annotations

import json

from .base import ToolDef, ToolRegistry, ToolResult
from ..text_edit import TEXT_EDITS_SCHEMA


def register_memory_tools(registry: ToolRegistry, memory_manager) -> None:
    def read_memory(scope: str) -> str | ToolResult:
        """读取全局记忆或当前项目记忆。用户指令由用户维护，不在本工具范围。"""
        if scope not in {"global", "project"}:
            return ToolResult.error(f"未知的记忆范围: {scope}")
        store = memory_manager.file_store
        path = store.path_for(scope)
        content, revision = store.read_with_revision(scope)
        return json.dumps({"path": str(path), "content": content, "revision": revision,
                           "chars": len(content), "max_chars": store.max_chars,
                           "remaining": store.max_chars - len(content)}, ensure_ascii=False)

    def save_memory(scope: str, expected_revision: str, content: str | None = None,
                    edits: list[dict[str, str]] | None = None) -> str | ToolResult:
        """原子保存完整内容或替换记忆片段。"""
        try:
            store = memory_manager.file_store
            path = store.write(scope, content, expected_revision=expected_revision, edits=edits)
        except ValueError as exc:
            return ToolResult.error(f"保存记忆失败: {exc}")
        return json.dumps({"status": "saved", "path": str(path), "revision": store.revision(scope)}, ensure_ascii=False)

    registry.register(
        ToolDef(
            name="read_memory",
            description="读取全局记忆或当前项目记忆。修改记忆前应先读取目标记忆取得 revision。用户指令已常驻上下文，由用户维护，模型不能修改。",
            parameters={
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["global", "project"],
                        "description": "global=全局记忆，project=当前项目记忆",
                    },
                },
                "required": ["scope"],
                "additionalProperties": False,
            },
            handler=read_memory,
        )
    )
    registry.register(
        ToolDef(
            name="save_memory",
            description="保存全局或当前项目记忆，content 全文与 edits 片段替换二选一；局部修改优先 edits。先用 read_memory 读取目标范围，传入读取到的 revision。执行字符限制和原子写入。用户指令由用户维护，不能写入。",
            parameters={
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["global", "project"],
                        "description": "global=全局记忆，project=当前项目记忆",
                    },
                    "content": {
                        "type": "string",
                        "description": "保存后的完整 Markdown 内容；与 edits 二选一",
                    },
                    "edits": TEXT_EDITS_SCHEMA,
                    "expected_revision": {"type": "string", "description": "读取目标记忆时返回的 revision"},
                },
                "required": ["scope", "expected_revision"],
                "additionalProperties": False,
            },
            handler=save_memory,
        )
    )
