"""主 Agent 的本会话历史检索工具。

与记忆子 Agent 的同类工具区别：
- session_id 由运行上下文注入，模型不能传参，天然不能跨会话读取；
- 不传摘要边界，压缩前的原文可以正常读取；
- 不绑定事件记忆的来源会话，也不含任何写工具。
"""

from __future__ import annotations

import json
from typing import Any

from .base import ToolDef, ToolRegistry, ToolResult
from ..memory.conversation import ConversationHistory


def _tidy(result: dict[str, Any]) -> dict[str, Any]:
    """精简轮次返回：去掉空字段、冗余 ID，时间转可读格式。"""
    for turn in result.get("turns", []):
        turn.pop("mode", None)
        turn.pop("start_message_id", None)
        turn.pop("end_message_id", None)
        turn.pop("final_message_id", None)
        turn.pop("error_message_id", None)
        if turn.get("status") == "completed":
            turn.pop("status", None)
        for message in turn.get("messages", []):
            if not message.get("attachments"):
                message.pop("attachments", None)
            if message.get("tool_name") is None:
                message.pop("tool_name", None)
            if "created_at" in message:
                message["created_at"] = ConversationHistory._timestamp(message["created_at"])
    # session_id 由上下文注入、模型无需知道；边界字段在不传边界时恒为空
    result.pop("session_id", None)
    result.pop("summary_boundary_message_id", None)
    if not result.get("background_summary"):
        result.pop("background_summary", None)
    return result


def _tidy_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    """只保留内容、总长和翻页位置。"""
    tidied = {"content": result["content"], "total_chars": result["total_chars"]}
    if result.get("next_offset") is not None:
        tidied["next_offset"] = result["next_offset"]
    if result.get("offset"):
        tidied["offset"] = result["offset"]
    return tidied


# 单次返回字符上限：超过就明确报错让模型缩小范围，不静默截断
MAX_RESULT_CHARS = 30000
# 每次用户提问的调用配额，防止无目的反复翻页把上下文顶爆
QUOTAS = {"search": 6, "turns": 12, "tool_result": 8}
# 单次可读轮次上限；full 模式带完整过程，限制更严
TURN_LIMITS = {"io": 5, "full": 2}


def register_history_tools(registry: ToolRegistry, memory) -> None:
    """注册本会话历史检索工具，与自动记忆开关无关。"""
    history = ConversationHistory(memory.store)

    def _calls(name: str) -> int:
        counters = getattr(memory, "_history_calls", None)
        if counters is None:
            counters = {}
            memory._history_calls = counters
        return int(counters.get(name, 0))

    def _spend(name: str) -> bool:
        used = _calls(name)
        if used >= QUOTAS[name]:
            return False
        memory._history_calls[name] = used + 1
        return True

    def _dumps(payload: dict[str, Any]) -> str | ToolResult:
        text = json.dumps(payload, ensure_ascii=False)
        if len(text) > MAX_RESULT_CHARS:
            return ToolResult.error(
                f"本次结果 {len(text)} 字符，超过单次上限 {MAX_RESULT_CHARS}；"
                "请减小 count（或改用 mode=\"io\"）后重试，不要一次读取过多轮次。",
                "RESULT_TOO_LARGE",
            )
        return text

    def history_search(query: str = "", limit: int = 8, offset: int = 0,
                       context: dict | None = None) -> str | ToolResult:
        session_id = (context or {}).get("session_id", "")
        if not session_id:
            return ToolResult.error("缺少会话上下文", "INVALID_CONTEXT")
        if not _spend("search"):
            return ToolResult.error(
                f"本次提问已检索 {QUOTAS['search']} 次，请根据已有结果作答；"
                "确实需要更多证据时改读具体轮次。",
                "QUOTA_EXCEEDED",
            )
        try:
            return _dumps(history.search(session_id, query, limit, offset))
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")

    def read_conversation_turns(anchor_message_id: int = 0, count: int = 3, mode: str = "io",
                                direction: str = "forward",
                                context: dict | None = None) -> str | ToolResult:
        session_id = (context or {}).get("session_id", "")
        if not session_id:
            return ToolResult.error("缺少会话上下文", "INVALID_CONTEXT")
        if mode not in TURN_LIMITS:
            return ToolResult.error("mode 必须是 io 或 full", "INVALID_ARGUMENT")
        if direction not in {"forward", "backward"}:
            return ToolResult.error("direction 必须是 forward 或 backward", "INVALID_ARGUMENT")
        if not _spend("turns"):
            return ToolResult.error(
                f"本次提问已读取 {QUOTAS['turns']} 次轮次，请根据已有内容作答。",
                "QUOTA_EXCEEDED",
            )
        count = min(max(int(count), 1), TURN_LIMITS[mode])
        try:
            result = history.read_turns(
                session_id, int(anchor_message_id), count, mode, direction, None, None,
            )
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        return _dumps(_tidy(result))

    def read_tool_result(message_id: int, offset: int = 0, max_chars: int = 4000,
                         context: dict | None = None) -> str | ToolResult:
        session_id = (context or {}).get("session_id", "")
        if not session_id:
            return ToolResult.error("缺少会话上下文", "INVALID_CONTEXT")
        if not _spend("tool_result"):
            return ToolResult.error(
                f"本次提问已读取 {QUOTAS['tool_result']} 次工具结果原文，请根据已有内容作答。",
                "QUOTA_EXCEEDED",
            )
        try:
            result = history.read_tool_result(
                session_id, int(message_id), max(int(offset), 0), min(max(int(max_chars), 1), 8000),
            )
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        return _dumps(_tidy_tool_result(result))

    registry.register(ToolDef(
        name="history_search",
        description=(
            "在本会话已被压缩的历史里检索助手当时的结论、改动和排查过程，定位早期轮次。"
            "用户的原始要求已随压缩说明原文附上，不需要用本工具重复查找。"
            "只覆盖压缩区；其后消息已在上下文中，无需检索。"
            "多个关键词用空格分隔，按重要性从高到低排列（靠前的词权重更高），全部按 OR 匹配。"
            "结果按关键词优先级排序，返回 turn_id、message_id、角色、时间和片段。"
            "不搜工具调用和工具结果，需要过程细节时用 read_conversation_turns(mode=\"full\")。"
            "不传 query 时返回压缩区间的轮次索引（最近在前）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "1–5 个具体关键词，空格分隔，重要的词放前面；省略则返回轮次索引",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "description": "默认 8"},
                "offset": {"type": "integer", "minimum": 0, "description": "配合 next_offset 翻页"},
            },
            "additionalProperties": False,
        },
        handler=history_search,
    ))

    registry.register(ToolDef(
        name="read_conversation_turns",
        description=(
            "按轮读取本会话的历史原文，包含已被摘要压缩的部分。"
            "默认读最近 3 轮的用户输入和最终答复（io）；full 模式额外返回工具调用名称、完整参数"
            "和工具结果引用，单次最多 2 轮、io 最多 5 轮。"
            "anchor_message_id 定位轮次（用 history_search 或翻页返回的 turn_id），"
            "不传则读最近轮次；direction 决定向前还是向后。"
            "用 previous_turn_id / next_turn_id 继续翻页，不要重复读同一段。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "anchor_message_id": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "定位消息所属轮次，优先使用返回的 turn_id 翻页 ID；不传读最近轮次",
                },
                "count": {"type": "integer", "minimum": 1, "maximum": 5,
                          "description": "轮数：io 最多 5，full 最多 2，默认 3"},
                "mode": {"type": "string", "enum": ["io", "full"], "description": "io=输入和最终答复，full=含过程"},
                "direction": {"type": "string", "enum": ["forward", "backward"],
                              "description": "forward 向较新轮次，backward 向更早轮次"},
            },
            "additionalProperties": False,
        },
        handler=read_conversation_turns,
    ))

    registry.register(ToolDef(
        name="read_tool_result",
        description=(
            "按字符范围读取某条工具结果的原文，包括另存文件的大结果；"
            "用轮次记录里的 result_message_id 定位，返回 next_offset 继续读取。"
            "摘要覆盖的旧工具结果同样可以读取。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "message_id": {"type": "integer", "description": "工具结果消息 ID（result_message_id）"},
                "offset": {"type": "integer", "minimum": 0},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 8000, "description": "默认 4000"},
            },
            "required": ["message_id"],
            "additionalProperties": False,
        },
        handler=read_tool_result,
    ))
