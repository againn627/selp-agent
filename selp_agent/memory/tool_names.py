"""记忆类工具名，供摘要过滤与工具注册保持一致。

记忆是独立存储（global.md / project.md），每次请求都会作为
system 内容注入；记忆工具的调用参数和返回都不是会话内容，任何情况下都不应
写进会话摘要。

只列主 Agent 可调的记忆工具。会话检索类工具
（history_search / read_conversation_turns / read_call_records）
读的就是会话内容，同样不在过滤范围内。
"""

from __future__ import annotations

MEMORY_TOOLS = frozenset({
    "read_memory",
    "save_memory",
})
