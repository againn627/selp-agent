"""Main-agent entry points into the dedicated memory agent."""

from __future__ import annotations

from concurrent.futures import CancelledError

from .base import ToolDef, ToolRegistry, ToolResult
from .status import CODE_CANCELLED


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
        try:
            return backend.memory_jobs.recall(session_id, memory.project_id, task.strip(), context=context)
        except CancelledError:
            return ToolResult("记忆查询已取消", code=CODE_CANCELLED)

    registry.register(ToolDef(
        name="remember_memory",
        description="异步请专职记忆 Agent 提取、整合或修正长期记忆；立即返回任务 ID，不等待写入。",
        parameters={"type": "object", "properties": {"task": {"type": "string", "description": "要记住或整理的具体事实及原因"}}, "required": ["task"], "additionalProperties": False},
        handler=remember_memory,
    ))
    registry.register(ToolDef(
        name="ask_memory",
        description=(
            "查询事件和其他会话中的历史事实。子 Agent 可以检索事件、历史消息，读取相关对话，"
            "必要时核对历史工具调用记录。它不能读取调用方当前会话、当前文件，不能执行命令或检查实时状态。"
            "task 写清具体对象和问题，不自行扩大用户要求。返回 findings 和 notes，说明历史结论、来源及必要限制；"
            "event_ids 可省略，采用结论时只引用实际提供的事件 ID；findings 为空表示未找到可靠结论。"
        ),
        parameters={"type": "object", "properties": {"task": {"type": "string", "description": "把指代换成具体对象的完整查询任务"}}, "required": ["task"], "additionalProperties": False},
        handler=ask_memory,
    ))
