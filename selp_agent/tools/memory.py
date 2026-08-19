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

    def get_tool_results(message_ids: list[int]) -> str:
        """批量获取历史工具结果（如被清除的 read_file、web_fetch 等结果）。"""
        if not message_ids:
            return "请提供 message_ids 参数"

        placeholders = ",".join("?" for _ in message_ids)
        rows = memory_manager.store.fetchall(
            f"SELECT id, kind, content, tool_name FROM messages WHERE id IN ({placeholders}) AND kind = 'tool_result'",
            tuple(message_ids),
        )
        if not rows:
            return "未找到任何匹配的工具结果"

        results = []
        for row in rows:
            content = row["content"]
            if content is None:
                content = "[空]"
            results.append(f"[ID={row['id']}] [{row['tool_name']}]\n{content}")
        return "\n\n---\n\n".join(results)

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
    registry.register(
        ToolDef(
            name="get_tool_results",
            description="批量获取历史工具执行结果。当上下文中显示\"[历史工具结果已清除]\"时，传入对应的消息 ID 可查看原始调用结果。",
            parameters={
                "type": "object",
                "properties": {
                    "message_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "需要获取结果的消息 ID 列表（可从上下文中看到被清除消息的 ID）",
                    },
                },
                "required": ["message_ids"],
            },
            handler=get_tool_results,
        )
    )
