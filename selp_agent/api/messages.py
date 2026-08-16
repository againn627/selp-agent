"""消息读取 API。"""

from __future__ import annotations

from fastapi import APIRouter, Query

from .._backend_ref import get_backend


router = APIRouter()


@router.get("/api/sessions/{session_id}/messages")
def get_messages(
    session_id: str,
    limit: int = Query(200, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
) -> dict:
    b = get_backend()
    messages = b.memory.store.sessions.get_recent_messages(
        session_id=session_id,
        limit=limit + 1,
        before_message_id=before_id,
    )
    has_more = len(messages) > limit
    if has_more:
        messages = messages[-limit:]
    return {
        "session_id": session_id,
        "messages": messages,
        "has_more": has_more,
    }
