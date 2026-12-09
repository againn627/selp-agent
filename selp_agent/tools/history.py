"""主 Agent 的历史检索工具（本会话 / 跨会话统一）。

三个工具共用一个 session 参数：
- 空 / 省略 → 其它会话（排除当前）；读取类工具因必须落到具体会话，空值会报错要求明确指定。
- "this" → 当前会话
- 具体 session_id → 指定会话

底层：搜索用 ChatSearch.search_flat（扫全库、只给人话片段），
读轮次 / 调用详情用 ConversationHistory.read_turns / read_call_records。
同一套工具也开放给 history 子 Agent（只读白名单）。
"""

from __future__ import annotations

import json
from typing import Any

from .base import ToolDef, ToolRegistry, ToolResult
from ..memory.conversation import ConversationHistory
from ..memory.chat_search import ChatSearch

MAX_RESULT_CHARS = 30000
SEARCH_LIMIT = 10
SESSION_LIST_LIMIT = 20
IO_TURN_LIMIT = 5
THIS_SESSION = {"this", "current", "当前", "本会话"}


def _timestamp(value: float) -> str:
    from ..timefmt import format_timestamp
    try:
        return format_timestamp(value)
    except Exception:
        return str(value)


def _resolve_session(session: str, current: str) -> str | None:
    """None = 其它全部会话（排除当前）；字符串 = 具体会话 ID。"""
    text = str(session or "").strip()
    if not text:
        return None
    if text.lower() in THIS_SESSION:
        return current
    return text


def _tidy(result: dict[str, Any]) -> dict[str, Any]:
    """精简轮次返回：去掉空字段、冗余 ID，时间转可读格式。"""
    for turn in result.get("turns", []):
        turn.pop("run_id", None)
        turn.pop("mode", None)
        turn.pop("start_message_id", None)
        turn.pop("end_message_id", None)
        turn.pop("final_message_id", None)
        turn.pop("error_message_id", None)
        if turn.get("status") == "completed":
            turn.pop("status", None)
        messages = turn.get("messages")
        if isinstance(messages, list):
            for message in messages:
                if not message.get("attachments"):
                    message.pop("attachments", None)
                if message.get("tool_name") is None:
                    message.pop("tool_name", None)
                if "created_at" in message:
                    message["created_at"] = _timestamp(message["created_at"])
    result.pop("summary_boundary_message_id", None)
    if not result.get("background_summary"):
        result.pop("background_summary", None)
    return result


def register_history_tools(registry: ToolRegistry, memory, *, exclude_session_id: str | None = None) -> None:
    """为子 Agent 单独注册工具并绑定排除的父会话，不修改主 Agent 的工具定义。"""
    store = memory.store
    chat = ChatSearch(store)
    history = ConversationHistory(store)
    other_sessions_only = exclude_session_id is not None

    def resolve_target(session: str, context: dict | None) -> tuple[str, str | None]:
        current = (exclude_session_id if other_sessions_only else
                   (context or {}).get("history_session_id") or (context or {}).get("session_id", ""))
        target = _resolve_session(session, current)
        if other_sessions_only and (not current or str(session or "").strip().lower() in THIS_SESSION
                                    or target == current):
            raise ValueError("只能查询其他会话，请使用搜索命中的 session_id")
        return current, target

    read_session_description = ("必填，搜索命中的其他会话 session_id" if other_sessions_only else
                                "'this'=当前会话；具体 session_id=其它会话；留空会报错")
    read_session_error = ("请传入搜索命中的 session_id" if other_sessions_only else
                          "读当前会话传 session='this'，读其它会话传具体 session_id。")

    def _dumps(payload: dict[str, Any]) -> str | ToolResult:
        text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        if len(text) > MAX_RESULT_CHARS:
            return ToolResult.error(
                f"本次结果 {len(text)} 字符，超过单次上限 {MAX_RESULT_CHARS}；"
                "请减小 limit / count 或 max_chars 后重试。",
                "RESULT_TOO_LARGE",
            )
        return text

    def history_search(query: str = "", session: str = "", limit: int = SEARCH_LIMIT,
                       offset: int = 0, include_tools: bool = False, context: dict | None = None) -> str | ToolResult:
        try:
            current, target = resolve_target(session, context)
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        try:
            limit = max(1, min(int(limit), SEARCH_LIMIT))
            offset = max(int(offset), 0)
        except (TypeError, ValueError):
            return ToolResult.error("limit / offset 必须是整数", "INVALID_ARGUMENT")

        # 空 query + 未指定会话：列最近其它会话，供模型挑一个 session_id 再精读。
        if not str(query or "").strip() and target is None:
            rows = store.sessions.list_sessions(limit=min(limit, SESSION_LIST_LIMIT) + 1,
                                               offset=offset, exclude_session_id=current, archived=None)
            items = [
                {
                    "session_id": str(r["id"]),
                    "title": r["title"] or "",
                    "project_id": r["project_id"] or "",
                    "updated_at": _timestamp(r["last_message_at"] or r["updated_at"] or 0),
                    "preview": (r["preview"] or "")[:120],
                }
                for r in rows[:limit]
            ]
            more = len(rows) > limit
            return _dumps({"mode": "sessions", "sessions": items, "has_more": more,
                           "next_offset": offset + len(items) if more else None,
                           "hint": "拿到 session_id 后用 read_conversation_turns(session=...) 精读。"})

        params: dict[str, Any] = {
            "query": str(query or ""),
            "include_tools": include_tools,
            "offset": offset,
            "limit": limit,
        }
        if target is None:
            params["exclude_session_id"] = current
        else:
            params["session_id"] = target
            if target == current and (context or {}).get("history_until_message_id"):
                params["end_message_id"] = context["history_until_message_id"]
        try:
            result = chat.search_flat(**params)
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        sessions: dict[str, dict[str, Any]] = {}
        for rank, h in enumerate(result.get("hits", [])[:limit], start=offset + 1):
            group = sessions.setdefault(h["session_id"], {
                "session_id": h["session_id"], "title": h.get("session_title", ""), "hits": [],
            })
            group["hits"].append({
                "rank": rank,
                "message_id": h["message_id"],
                "anchor_message_id": h.get("turn_message_id", 0),
                "role": h["role"],
                "kind": h.get("kind"),
                "tool_name": h.get("tool_name"),
                "created_at": _timestamp(h["created_at"]),
                "snippet": h.get("snippet", ""),
            })
        scope = "其它会话" if target is None else ("当前会话" if target == current else f"会话 {target}")
        return _dumps({
            "mode": "hits", "scope": scope, "total": result["total"], "sessions": list(sessions.values()),
            "next_offset": result.get("next_offset"),
            "hint": "拿 session_id + anchor_message_id 用 read_conversation_turns(session=...) 精读；"
                    "没命中就换词或把 session 留空搜其它会话。" if sessions else
                    "未命中：换更具体的关键词，或把 session 留空搜其它会话。",
        })

    def read_conversation_turns(session: str = "", anchor_message_id: int = 0, count: int = 3,
                                mode: str = "io", direction: str = "forward",
                                context: dict | None = None) -> str | ToolResult:
        try:
            current, target = resolve_target(session, context)
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        if target is None:
            return ToolResult.error(
                read_session_error,
                "INVALID_ARGUMENT",
            )
        if not target or not store.sessions.get_session(target):
            return ToolResult.error("会话不存在", "INVALID_ARGUMENT")
        if mode not in {"io", "full"}:
            return ToolResult.error("mode 必须是 io 或 full", "INVALID_ARGUMENT")
        if direction not in {"forward", "backward"}:
            return ToolResult.error("direction 必须是 forward 或 backward", "INVALID_ARGUMENT")
        try:
            count = max(int(count), 1)
        except (TypeError, ValueError):
            return ToolResult.error("count 必须是整数", "INVALID_ARGUMENT")
        if mode == "io":
            count = min(count, IO_TURN_LIMIT)
        try:
            result = history.read_turns(
                target, int(anchor_message_id), count, mode, direction, (context or {}).get("history_until_message_id") if target == current else None, None,
                max_chars=MAX_RESULT_CHARS,
            )
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        return _dumps(_tidy(result))

    def read_call_records(session: str = "", ids: list[int] | None = None, part: str = "both",
                          offset: int = 0, max_chars: int = 4000,
                          context: dict | None = None) -> str | ToolResult:
        try:
            current, target = resolve_target(session, context)
        except ValueError as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        if target is None:
            return ToolResult.error(
                read_session_error,
                "INVALID_ARGUMENT",
            )
        if not target or not store.sessions.get_session(target):
            return ToolResult.error("会话不存在", "INVALID_ARGUMENT")
        if part not in {"both", "args", "result"}:
            return ToolResult.error("part 必须是 both / args / result", "INVALID_ARGUMENT")
        if not ids:
            return ToolResult.error("ids 不能为空", "INVALID_ARGUMENT")
        try:
            bound = (context or {}).get("history_until_message_id")
            if bound and target == current and any(int(i) > bound for i in ids):
                raise ValueError("消息超出本次交接边界")
            result = history.read_call_records(
                target, [int(i) for i in ids], part, int(offset), int(max_chars),
            )
        except (ValueError, TypeError) as exc:
            return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        return _dumps(result)

    registry.register(ToolDef(
        name="history_search",
        description=(
            "搜历史会话正文，命中按会话分组返回 sessions：每组带 session_id、title，hits 带片段、message_id 和 anchor_message_id；rank 是本次搜索的命中顺序。"
            + ("session 留空搜索其他会话，也可指定搜索命中的 session_id；只能查询其他会话。" if other_sessions_only else
            "session 省略/留空 = 搜其它全部会话（自动排除当前），这是最常用方式——开始时通常不知道 session_id；"
            "session='this' = 只搜当前会话（含压缩前的历史）；session=具体 session_id = 只搜该会话。"
            ) +
            "多个关键词空格分隔按 OR 匹配。query 留空且 session 留空时，按时间列最近其它会话。"
            "include_tools=true 可搜索工具名称、参数与结果；默认只搜对话。只给片段不给全文，看原文拿坐标去 read_conversation_turns。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "include_tools": {"type": "boolean", "default": False, "description": "是否搜索工具调用参数和结果，默认 false"},
                "query": {"type": "string", "description": "搜索关键词，空格分隔；留空则列最近会话"},
                "session": {"type": "string", "description": "选填；留空=其他会话；也可传搜索命中的 session_id" if other_sessions_only else "选填；留空=其它全部会话；'this'=当前会话；具体 session_id=该会话"},
                "limit": {"type": "integer", "minimum": 1, "maximum": SEARCH_LIMIT, "description": f"默认 {SEARCH_LIMIT}"},
                "offset": {"type": "integer", "minimum": 0, "description": "配合 next_offset 翻页"},
            },
            "additionalProperties": False,
        },
        handler=history_search,
    ))

    registry.register(ToolDef(
        name="read_conversation_turns",
        description=(
            ("按轮读取其他会话的历史原文，session 必须传搜索命中的 session_id。" if other_sessions_only else
            "按轮读取指定会话的历史原文。session='this' 读当前会话，session=具体 session_id 读其它会话；"
            "session 留空会报错（读工具必须落到具体会话，与 search 的‘空=其它全部’不同）。"
            ) +
            "io 模式（默认）只返回用户输入和最终答复，一次最多 5 轮；"
            "full 模式含工具调用与结果，带 read_with 的条目可用 read_call_records 读全文。"
            "anchor_message_id 用 history_search 返回的 anchor_message_id 或上一页翻页 ID；不传读最近轮次。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": read_session_description},
                "anchor_message_id": {"type": "integer", "minimum": 0, "description": "定位轮次；不传读最近轮次"},
                "count": {"type": "integer", "minimum": 1, "description": "轮数，默认 3；io 最多 5 轮"},
                "mode": {"type": "string", "enum": ["io", "full"], "description": "io=人话，full=含工具调用"},
                "direction": {"type": "string", "enum": ["forward", "backward"], "description": "默认 forward"},
            },
            "required": ["session"] if other_sessions_only else [],
            "additionalProperties": False,
        },
        handler=read_conversation_turns,
    ))

    registry.register(ToolDef(
        name="read_call_records",
        description=(
            ("读取其他会话中工具调用的参数与结果，session 必须传搜索命中的 session_id。" if other_sessions_only else
            "读取指定会话中工具调用的入参与结果原文。session='this' 或具体 session_id（留空会报错）。"
            ) +
            "ids 一次 1–10 个消息 ID，传调用或结果记录 ID 均可，后端按调用配对返回；"
            "part 选 both / args / result，超长用 offset + max_chars 分页。"
            "仅当需要核对工具参数或结果细节时用，常规查历史用 read_conversation_turns。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": read_session_description},
                "ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 10, "description": "消息 ID 列表"},
                "part": {"type": "string", "enum": ["both", "args", "result"], "description": "默认 both"},
                "offset": {"type": "integer", "minimum": 0, "description": "默认 0"},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 15000, "description": "默认 4000"},
            },
            "required": ["session", "ids"] if other_sessions_only else ["ids"],
            "additionalProperties": False,
        },
        handler=read_call_records,
    ))
