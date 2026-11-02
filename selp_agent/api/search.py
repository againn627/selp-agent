"""全局对话搜索。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from .._backend_ref import get_backend
from ..memory.chat_search import ChatSearch


router = APIRouter()


@router.get("/api/search")
def search_messages(
    q: str = Query("", max_length=200),
    scope: str = Query("all", pattern="^(all|project)$"),
    project_id: str | None = None,
    include_tools: bool = False,
    limit: int = Query(30, ge=1, le=100),
) -> dict[str, Any]:
    """跨会话搜索对话内容；q 为空时直接返回空结果，不查库。"""
    if not q.strip():
        return {"query": "", "terms": [], "session_count": 0, "hit_total": 0,
                "sessions": [], "truncated": False, "include_tools": include_tools, "scope": scope}
    try:
        return ChatSearch(get_backend().store).search(
            query=q, scope=scope, project_id=project_id,
            include_tools=include_tools, session_limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/search/session/{session_id}")
def search_in_session(
    session_id: str,
    q: str = Query("", max_length=200),
    include_tools: bool = False,
    offset: int = Query(3, ge=0),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    """展开单个会话里的更多命中。"""
    if not q.strip():
        return {"session_id": session_id, "total": 0, "hits": [], "next_offset": None}
    try:
        return ChatSearch(get_backend().store).hits_in_session(
            query=q, session_id=session_id, include_tools=include_tools,
            offset=offset, limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
