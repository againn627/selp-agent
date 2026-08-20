"""Global and project memory documents."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .._backend_ref import get_backend


router = APIRouter()
MemoryScope = Literal["global", "project"]


class SaveMemoryReq(BaseModel):
    content: str


def _memory_document(store, scope: MemoryScope) -> dict[str, Any]:
    path = store.path_for(scope)
    content = store.read_full(scope)
    return {
        "scope": scope,
        "content": content,
        "path": str(path),
        "exists": path.exists(),
        "chars": len(content),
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
        store.write(scope, req.content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "ok", "memory": _memory_document(store, scope)}
