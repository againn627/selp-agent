"""Main-agent entry points into the dedicated memory agent."""

from __future__ import annotations

import re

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

    def ask_memory(query: str, context: dict | None = None) -> str | ToolResult:
        if not backend.memory_enabled:
            return ToolResult.error("自动记忆已关闭")
        if not query.strip():
            return ToolResult.error("记忆查询不能为空")
        session_id = (context or {}).get("session_id", "")
        answer = backend.memory_jobs.recall(session_id, memory.project_id, query.strip())
        memory.available_event_ids.update(re.findall(r"\b[0-9a-f]{32}\b", answer))
        return answer

    registry.register(ToolDef(
        name="remember_memory",
        description="异步请专职记忆 Agent 提取、整合或修正长期记忆；立即返回任务 ID，不等待写入。",
        parameters={"type": "object", "properties": {"task": {"type": "string", "description": "要记住或整理的具体事实及原因"}}, "required": ["task"]},
        handler=remember_memory,
    ))
    registry.register(ToolDef(
        name="ask_memory",
        description="按需询问专职记忆 Agent，语义查找全局、项目或事件记忆及必要的来源证据。已有结果足够时不重复查询。",
        parameters={"type": "object", "properties": {"query": {"type": "string", "description": "补全当前对话指代后的明确记忆查询主题；记忆 Agent 不读取当前会话"}}, "required": ["query"]},
        handler=ask_memory,
    ))
