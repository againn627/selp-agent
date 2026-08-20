"""长期记忆和历史工具结果查询工具。"""

from __future__ import annotations

from .base import ToolDef, ToolRegistry


def register_memory_tools(registry: ToolRegistry, memory_manager) -> None:
    def read_memory(scope: str) -> str:
        """读取记忆维护规范、全局记忆或当前项目记忆。"""
        if scope not in {"rules", "global", "project"}:
            return f"未知的记忆范围: {scope}"
        store = memory_manager.file_store
        path = store.path_for(scope)
        content = store.read_full(scope)
        if not content:
            return f"记忆文件尚未创建或内容为空: {path}"
        return f"记忆文件: {path}\n\n{content}"

    def save_memory(scope: str, content: str) -> str:
        """原子保存全局记忆或当前项目记忆。"""
        try:
            path = memory_manager.file_store.write(scope, content)
        except ValueError as exc:
            return f"保存记忆失败: {exc}"
        return f"已保存记忆: {path} ({len(content)} 字符)"

    registry.register(
        ToolDef(
            name="read_memory",
            description="读取记忆维护规范、全局记忆或当前项目记忆。修改记忆前应先读取 rules 和目标范围。",
            parameters={
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["rules", "global", "project"],
                        "description": "rules=维护规范，global=全局记忆，project=当前项目记忆",
                    },
                },
                "required": ["scope"],
            },
            handler=read_memory,
        )
    )
    registry.register(
        ToolDef(
            name="save_memory",
            description="保存完整的全局记忆或当前项目记忆，自动使用当前项目对应路径并执行字符限制和原子写入。",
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
                        "description": "保存后的完整 Markdown 内容，不是增量片段",
                    },
                },
                "required": ["scope", "content"],
            },
            handler=save_memory,
        )
    )
