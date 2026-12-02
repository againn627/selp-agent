"""长期记忆和历史工具结果查询工具。"""

from __future__ import annotations

import json

from .base import ToolDef, ToolRegistry, ToolResult
from ..memory.file_memory import memory_documents_dir

MEMORY_EDITS_SCHEMA = {
    "type": "array",
    "minItems": 1,
    "description": "按顺序执行的记忆编辑。append 新增，edit 修改，delete 删除；全部校验成功后一次保存。",
    "items": {
        "oneOf": [
            {"type": "object", "properties": {
                "action": {"type": "string", "enum": ["append"]},
                "new_string": {"type": "string", "minLength": 1, "description": "要新增的内容，无需提供旧记忆；自动补齐与原内容之间的换行"},
            }, "required": ["action", "new_string"], "additionalProperties": False},
            {"type": "object", "properties": {
                "action": {"type": "string", "enum": ["edit"]},
                "old_string": {"type": "string", "minLength": 1, "description": "必须唯一匹配的原文"},
                "new_string": {"type": "string", "minLength": 1, "description": "替换后的内容；删除请使用 delete"},
            }, "required": ["action", "old_string", "new_string"], "additionalProperties": False},
            {"type": "object", "properties": {
                "action": {"type": "string", "enum": ["delete"]},
                "old_string": {"type": "string", "minLength": 1, "description": "要删除的原文，必须唯一匹配；不会删除记忆文件"},
            }, "required": ["action", "old_string"], "additionalProperties": False},
        ],
    },
}

MEMORY_SCOPE_DESCRIPTION = "global=用户稳定信息与跨项目通用偏好；project=当前项目长期约定、架构边界及可复用经验"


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
                           "remaining": store.max_chars - len(content),
                           "documents_dir": str(memory_documents_dir(scope, store.project_id))}, ensure_ascii=False)

    def save_memory(scope: str, expected_revision: str, edits: list[dict[str, str]]) -> str | ToolResult:
        """原子执行新增、修改和删除，不允许模型改写用户指令。"""
        try:
            store = memory_manager.file_store
            path, revision = store.edit(scope, expected_revision, edits)
        except ValueError as exc:
            return ToolResult.error(f"保存记忆失败: {exc}")
        return json.dumps({"status": "saved", "path": str(path), "revision": revision}, ensure_ascii=False)

    registry.register(
        ToolDef(
            name="read_memory",
            description="读取全局记忆或当前项目记忆，返回正文、revision、容量与 documents_dir（详细资料目录）。修改前先读取以取得 revision；详细资料用文件工具维护。用户指令已常驻上下文，由用户维护，模型不能修改。",
            parameters={
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["global", "project"],
                        "description": MEMORY_SCOPE_DESCRIPTION,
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
            description="用 edits 维护全局或当前项目记忆，每项 action 为 append（只传 new_string）、edit（传 old_string/new_string）或 delete（只传 old_string）。append 可初始化空记忆，新增无需携带旧内容；修改和删除必须唯一匹配。按顺序处理整批，任何一项失败都不保存。先用 read_memory 取得 expected_revision；版本冲突时重新读取。保留字数限制，用户指令不可写。",
            parameters={
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["global", "project"],
                        "description": MEMORY_SCOPE_DESCRIPTION,
                    },
                    "edits": MEMORY_EDITS_SCHEMA,
                    "expected_revision": {"type": "string", "description": "读取目标记忆时返回的 revision"},
                },
                "required": ["scope", "expected_revision", "edits"],
                "additionalProperties": False,
            },
            handler=save_memory,
        )
    )
