"""会话管理 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .._backend_ref import get_backend


router = APIRouter()


class CreateSessionReq(BaseModel):
    title: str = "新会话"


class PatchSessionReq(BaseModel):
    title: str | None = None


@router.get("/api/sessions")
def list_sessions(limit: int = 10) -> dict[str, Any]:
    b = get_backend()
    return {
        "sessions": b.memory.list_sessions(limit=limit),
        "current_session_id": b.session_id,
    }


@router.get("/api/sessions/last")
def get_last_session() -> dict[str, Any] | None:
    b = get_backend()
    return b.memory.get_last_session()


@router.post("/api/sessions")
def create_session(req: CreateSessionReq) -> dict[str, Any]:
    b = get_backend()
    session_id = b.memory.create_session(req.title)
    b.session_id = session_id
    b.memory.current_session_id = session_id
    return {"id": session_id, "title": req.title}


@router.patch("/api/sessions/{session_id}")
def patch_session(session_id: str, req: PatchSessionReq) -> dict[str, Any]:
    b = get_backend()
    if req.title is not None:
        b.memory.update_session_title(session_id, req.title)
    return {"status": "ok"}


@router.delete("/api/sessions/{session_id}")
def delete_session(session_id: str) -> dict[str, Any]:
    b = get_backend()
    ok = b.memory.delete_session(session_id)
    if not ok:
        raise HTTPException(404, "会话不存在")
    if b.session_id == session_id:
        last = b.memory.get_last_session()
        if last:
            b.session_id = last["id"]
        else:
            b.session_id = b.memory.create_session("新会话")
        b.memory.current_session_id = b.session_id
    return {
        "status": "ok",
        "current_session_id": b.session_id,
        "sessions": b.memory.list_sessions(limit=10),
    }


@router.post("/api/sessions/{session_id}/switch")
def switch_session(session_id: str) -> dict[str, Any]:
    b = get_backend()
    cur = b.session_id
    with b._runners_lock:
        runner = b._active_runners.pop(cur, None)
    if runner and runner.is_alive():
        try:
            runner.cancel(timeout=2.0)
        except Exception:
            pass
    b.session_id = session_id
    b.memory.current_session_id = session_id
    return {"status": "ok", "session_id": session_id}
