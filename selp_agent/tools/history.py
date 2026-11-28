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
        if not isinstance(turn.get("messages"), list):
            # 降级成轮次坐标时没有 messages 列表，只有 range 和工具调用计数。
            continue
        for message in turn["messages"]:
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


# 单次返回字符上限：full 超出预算会自动降级，这个上限只用于强制收窄 history_search
MAX_RESULT_CHARS = 30000
# io 模式一次最多读几轮；full 的轮数不设上限，改为按字符预算逐级降级
IO_TURN_LIMIT = 5


def register_history_tools(registry: ToolRegistry, memory) -> None:
    """注册本会话历史检索工具，与自动记忆开关无关。"""
    history = ConversationHistory(memory.store)

    def _dumps(payload: dict[str, Any]) -> str | ToolResult:
        text = json.dumps(payload, ensure_ascii=False)
        if len(text) > MAX_RESULT_CHARS:
            return ToolResult.error(
                f"本次结果 {len(text)} 字符，超过单次上限 {MAX_RESULT_CHARS}；"
                "请减小 limit 后重试，不要一次读取过多结果。",
                "RESULT_TOO_LARGE",
            )
        return text

    def history_search(query: str = "", limit: int = 8, offset: int = 0,
                       context: dict | None = None) -> str | ToolResult:
        session_id = (context or {}).get("session_id", "")
        if not session_id:
            return ToolResult.error("缺少会话上下文", "INVALID_CONTEXT")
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
        if mode not in {"io", "full"}:
            return ToolResult.error("mode 必须是 io 或 full", "INVALID_ARGUMENT")
        if direction not in {"forward", "backward"}:
            return ToolResult.error("direction 必须是 forward 或 backward", "INVALID_ARGUMENT")
        count = max(int(count), 1)
        if mode == "io":
            count = min(count, IO_TURN_LIMIT)
        try:
            result = history.read_turns(
                session_id, int(anchor_message_id), count, mode, direction, None, None,
                max_chars=MAX_RESULT_CHARS,
            )
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        return json.dumps(_tidy(result), ensure_ascii=False)

    def read_call_records(ids: list[int], part: str = "both", offset: int = 0,
                          max_chars: int = 4000, context: dict | None = None) -> str | ToolResult:
        session_id = (context or {}).get("session_id", "")
        if not session_id:
            return ToolResult.error("缺少会话上下文", "INVALID_CONTEXT")
        try:
            result = history.read_call_records(
                session_id, ids, part, int(offset), int(max_chars),
            )
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        return json.dumps(result, ensure_ascii=False)

    registry.register(ToolDef(
        name="history_search",
        description=(
            "在本会话已被压缩的历史里检索助手当时的结论、改动和排查过程，定位早期轮次。"
            "用户的原始要求已随压缩说明原文附上，不需要用本工具重复查找。"
            "只覆盖压缩区；其后消息已在上下文中，无需检索。"
            "多个关键词用空格分隔，按重要性从高到低排列（靠前的词权重更高），全部按 OR 匹配。"
            "结果按关键词优先级排序，返回 anchor_message_id、message_id、角色、时间和片段。"
            "不搜工具调用和工具结果，需要过程细节时用 read_conversation_turns(mode=\"full\")。"
            "不传 query 时返回压缩区间的轮次索引（最近在前）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "1–8 个具体关键词，空格分隔，重要的词放前面；省略则返回轮次索引",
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
            "默认读最近 3 轮的用户输入和最终答复（io，一次最多 5 轮）；"
            "full 模式额外返回过程，工具调用和它的结果合并成一条记录，参数和结果做了截断，"
            "带 read_with 的记录可用 read_call_records 读完整内容。"
            "full 不限制轮数，过程过多时会自动降级并在 truncated_note 里说明。"
            "anchor_message_id 定位轮次（用 history_search 或翻页返回的 anchor_message_id），"
            "不传则读最近轮次；direction 决定向前还是向后。"
            "用 previous_message_id / next_message_id 继续翻页，不要重复读同一段。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "anchor_message_id": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "定位消息所属轮次，优先使用返回的 anchor_message_id 翻页 ID；不传读最近轮次",
                },
                "count": {"type": "integer", "minimum": 1,
                          "description": "轮数，默认 3；io 一次最多 5 轮，full 不限"},
                "mode": {"type": "string", "enum": ["io", "full"],
                         "description": "io=输入和最终答复，full=含工具调用与结果"},
                "direction": {"type": "string", "enum": ["forward", "backward"],
                              "description": "forward 向较新轮次，backward 向更早轮次"},
            },
            "additionalProperties": False,
        },
        handler=read_conversation_turns,
    ))

    registry.register(ToolDef(
        name="read_call_records",
        description=(
            "读取工具调用的入参与结果原文。ids 可一次传 1–10 个消息 ID，"
            "传调用记录 ID 或结果记录 ID 都行，后端按同一次调用配对返回。"
            "part 选 both / args / result，只关心其中一半时用它收窄。"
            "正文超过 max_chars 时用 offset 配合返回的 next_offset 继续读。"
            "轮次记录里带 read_with 的条目就是从这里读完整内容。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1,
                        "maxItems": 10, "description": "消息 ID，1–10 个"},
                "part": {"type": "string", "enum": ["both", "args", "result"], "description": "默认 both"},
                "offset": {"type": "integer", "minimum": 0, "description": "默认 0"},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 15000, "description": "默认 4000"},
            },
            "required": ["ids"],
            "additionalProperties": False,
        },
        handler=read_call_records,
    ))
