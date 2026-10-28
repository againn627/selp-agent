"""记忆类工具名，供摘要过滤与工具注册保持一致。

记忆是独立存储（global.md / project.md / 事件记忆），每次请求都会作为
system 内容注入；记忆工具的调用参数和返回都不是会话内容，任何情况下都不应
写进会话摘要。
"""

from __future__ import annotations

MEMORY_TOOLS = frozenset({
    # 主 Agent 的记忆读写与记忆 Agent 入口
    "ask_memory",
    "remember_memory",
    "read_memory",
    "save_memory",
    # 记忆 Agent 的读写工具（可能随主 Agent 历史记录出现）
    "list_memory_projects",
    "search_event_memories",
    "read_event_memory",
    "save_event_memory",
})
