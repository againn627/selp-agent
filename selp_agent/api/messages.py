"""消息读取 API。"""

from __future__ import annotations

from fastapi import APIRouter

from .._backend_ref import get_backend


router = APIRouter()


@router.get("/api/sessions/{session_id}/messages")
def get_messages(session_id: str, limit: int = 200) -> dict:
    b = get_backend()
    messages = b.memory.store.sessions.get_recent_messages(
        session_id=session_id, limit=limit,
    )
    return {"session_id": session_id, "messages": messages}
