"""历史工具结果查询工具。"""

from __future__ import annotations

from .base import ToolDef, ToolRegistry


def register_memory_tools(registry: ToolRegistry, memory_manager) -> None:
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
