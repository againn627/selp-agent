"""消息读取 API。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from .._backend_ref import get_backend
from ..memory.sub_manager import SubMemory


router = APIRouter()
RETRYABLE_TOOLS = {
    "read_file",
    "read_image",
    "list_files",
    "glob_files",
    "grep_files",
    "web_fetch",
    "read_memory",
    "ask_memory",
    "read_skill",
    "call_agent",
}


@router.get("/api/sessions/{session_id}/changes")
def list_changes(session_id: str) -> dict:
    backend = get_backend()
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    return {"changes": backend.store.changes.list(session_id)}


@router.get("/api/sessions/{session_id}/changes/{run_id}")
def get_changes(session_id: str, run_id: str) -> dict:
    changes = get_backend().store.changes.get(session_id, run_id)
    if changes is None:
        raise HTTPException(404, "变更记录不存在")
    return changes


def _enrich_sub_agent(messages: list[dict], sub_memory: SubMemory) -> None:
    import json
    for item in messages:
        sub_session_id = item.get("sub_session_id")
        if not sub_session_id or item.get("tool_name") != "call_agent":
            continue
        info = sub_memory.get_session_info(sub_session_id)
        item["sub_agent_status"] = info["status"]
        item["sub_agent_type"] = info["agent_type"]
        children: list[dict] = []
        pending: dict[str, dict] = {}
        for message in sub_memory.get_messages_since(sub_session_id):
            kind = message.get("kind") or message.get("role")
            if kind == "thinking":
                children.append({
                    "id": message.get("id"),
                    "role": "thinking",
                    "kind": "thinking",
                    "content": message.get("content", ""),
                    "created_at": message.get("created_at"),
                    "attachments": message.get("attachments") or [],
                })
            elif kind == "assistant":
                children.append({
                    "id": message.get("id"),
                    "role": "assistant",
                    "kind": "assistant",
                    "content": message.get("content", ""),
                    "created_at": message.get("created_at"),
                    "attachments": message.get("attachments") or [],
                    "event_ids": message.get("event_ids") or [],
                })
            elif kind == "tool_call":
                child = {
                    "id": message.get("id"),
                    "role": "tool",
                    "kind": "tool_call",
                    "content": "",
                    "tool_name": message.get("tool_name", ""),
                    "tool_args": json.dumps(message.get("tool_args") or {}, ensure_ascii=False),
                    "tool_call_id": message.get("tool_call_id", ""),
                    "created_at": message.get("created_at"),
                }
                pending[child["tool_call_id"] or child["tool_name"]] = child
                children.append(child)
            elif kind == "tool_result":
                key = message.get("tool_call_id", "") or message.get("tool_name", "")
                if key in pending:
                    pending[key]["tool_result"] = message.get("content", "")
                    pending[key]["code"] = message.get("code", "OK")
                    pending[key]["attachments"] = message.get("attachments") or []
                else:
                    children.append({
                        "id": message.get("id"),
                        "role": "tool_result",
                        "kind": "tool_result",
                        "content": message.get("content", ""),
                        "tool_name": message.get("tool_name", ""),
                        "tool_call_id": message.get("tool_call_id", ""),
                        "created_at": message.get("created_at"),
                        "code": message.get("code", "OK"),
                        "attachments": message.get("attachments") or [],
                    })
        item["sub_agent_messages"] = children


@router.get("/api/sessions/{session_id}/turns")
def get_turns(session_id: str) -> dict:
    b = get_backend()
    return {"session_id": session_id, "turns": b.store.sessions.get_user_turns(session_id)}


@router.get("/api/sessions/{session_id}/messages")
def get_messages(
    session_id: str,
    limit: int = Query(200, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
) -> dict:
    b = get_backend()
    messages = b.store.sessions.get_recent_messages(
        session_id=session_id,
        limit=limit + 1,
        before_message_id=before_id,
    )
    has_more = len(messages) > limit
    if has_more:
        messages = messages[-limit:]
    tool_calls = {
        message.get("tool_call_id"): message
        for message in messages
        if message.get("kind") == "tool_call" and message.get("tool_call_id")
    }
    for message in messages:
        sub_session_id = message.get("sub_session_id")
        if sub_session_id and message.get("kind") == "tool_result":
            call = tool_calls.get(message.get("tool_call_id"))
            if call is not None:
                call["sub_session_id"] = sub_session_id
    _enrich_sub_agent(messages, SubMemory(b.store))
    return {
        "session_id": session_id,
        "messages": messages,
        "has_more": has_more,
    }


@router.post("/api/sessions/{session_id}/messages/{message_id}/rewind")
def rewind_message(session_id: str, message_id: int) -> dict[str, str]:
    backend = get_backend()
    if backend.run_manager.is_running(session_id):
        raise HTTPException(409, "任务运行中，不能重新编辑")
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    try:
        text = backend.store.sessions.rewind_latest_user_message(
            session_id,
            message_id,
            RETRYABLE_TOOLS,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"status": "ok", "text": text}
