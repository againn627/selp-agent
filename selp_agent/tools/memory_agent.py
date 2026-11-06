"""Main-agent entry points into the dedicated memory agent."""

from __future__ import annotations

from .base import ToolDef, ToolRegistry, ToolResult


def register_memory_agent_tools(registry: ToolRegistry, backend, memory) -> None:
    def remember_memory(task: str, context: dict | None = None) -> str | ToolResult:
        if not backend.memory_enabled:
            return ToolResult.error("自动记忆已关闭")
        if not task.strip():
            return ToolResult.error("记忆任务不能为空")
        session_id = (context or {}).get("session_id", "")
        row = backend.store.fetchone("SELECT MAX(id) AS id FROM messages WHERE session_id = ?", (session_id,))
        until = int(row["id"] or 0) if row else 0
        job_id = backend.memory_jobs.enqueue_remember(session_id, task.strip(), until)
        return f"记忆任务已异步提交（{job_id}）。完成后会在界面提示；现在继续正常任务。"

    def ask_memory(task: str, context: dict | None = None) -> str | ToolResult:
        if not backend.memory_enabled:
            return ToolResult.error("自动记忆已关闭")
        if not task.strip():
            return ToolResult.error("记忆查询任务不能为空")
        session_id = (context or {}).get("session_id", "")
        return backend.memory_jobs.recall(session_id, memory.project_id, task.strip())

    registry.register(ToolDef(
        name="remember_memory",
        description="异步请专职记忆 Agent 提取、整合或修正长期记忆；立即返回任务 ID，不等待写入。",
        parameters={"type": "object", "properties": {"task": {"type": "string", "description": "要记住或整理的具体事实及原因"}}, "required": ["task"], "additionalProperties": False},
        handler=remember_memory,
    ))
    registry.register(ToolDef(
        name="ask_memory",
        description=(
            "向专职记忆 Agent 交办一个查询任务，由它检索事件记忆、核对历史会话后给出带事件 ID 的结论。"
            "memory Agent 看不到当前会话，所以 task 必须把指代换成具体对象，写清是什么东西、发生了什么、需要哪方面的结论。"
            "例（假设场景，只示范写法）：查一下支付回调超时那个问题，当时是怎么定位的、最终怎么改的，"
            "后来有没有回滚过；如果回滚了，说明原因和现在的处理方式。"
            "反例：“压缩”（只有关键词）；“上次那个 bug”（子 Agent 不知道指哪一个）。"
            "返回 JSON：findings 是可直接采用的结论及支撑它的事件 ID，notes 说明检索范围和不确定之处。"
            "采纳其中结论时，把对应 event_ids 并集填入引用块；findings 为空时结合 notes 说明没查到。"
        ),
        parameters={"type": "object", "properties": {"task": {"type": "string", "description": "把指代换成具体对象的完整查询任务"}}, "required": ["task"], "additionalProperties": False},
        handler=ask_memory,
    ))
