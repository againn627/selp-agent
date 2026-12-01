"""Global and project memory documents.

设置页提供用户指令和记忆编辑；模型工具仍禁止写用户指令。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .._backend_ref import get_backend
from ..memory.query_history import list_queries, query_steps


router = APIRouter()
MemoryScope = Literal["instructions", "global", "project"]


class SaveMemoryReq(BaseModel):
    content: str
    expected_revision: str | None = None


@router.get("/api/memory-queries")
def get_memory_queries(before: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)) -> dict:
    return list_queries(get_backend().store, before, limit)


@router.get("/api/memory-queries/{record_id}/steps")
def get_memory_query_steps(record_id: int, after: int = Query(0, ge=0),
                           limit: int = Query(30, ge=1, le=50)) -> dict:
    result = query_steps(get_backend().store, record_id, after, limit)
    if result is None:
        raise HTTPException(404, "查询记录不存在")
    return result


def _memory_document(store, scope: MemoryScope) -> dict[str, Any]:
    path = store.path_for(scope)
    content, revision = store.read_with_revision(scope)
    return {
        "scope": scope,
        "content": content,
        "path": str(path),
        "exists": path.exists(),
        "chars": len(content),
        "revision": revision,
    }


@router.get("/api/memories")
def get_memories(project_id: str = Query("default")) -> dict[str, Any]:
    backend = get_backend()
    try:
        memory = backend.memory_for_project(project_id)
        project = backend.store.projects.get(project_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {
        "instructions": _memory_document(memory.file_store, "instructions"),
        "global": _memory_document(memory.file_store, "global"),
        "project": _memory_document(memory.file_store, "project"),
        "project_hash_id": project_id,
        "project_name": project["name"] if project else "未知项目",
        "max_chars": memory.file_store.max_chars,
    }


@router.put("/api/memories/{scope}")
def save_memory(
    scope: MemoryScope,
    req: SaveMemoryReq,
    project_id: str = Query("default"),
) -> dict[str, Any]:
    try:
        store = get_backend().memory_for_project(project_id).file_store
        if scope == "instructions":
            store.write_instructions(req.content, expected_revision=req.expected_revision)
        else:
            store.write(scope, req.content, expected_revision=req.expected_revision)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "ok", "memory": _memory_document(store, scope)}
