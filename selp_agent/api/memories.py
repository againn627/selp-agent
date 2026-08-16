"""文件化长期记忆 API。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .._backend_ref import get_backend
from ..config import get_current_project_hash


router = APIRouter()
MemoryScope = Literal["global", "project"]


class SaveMemoryReq(BaseModel):
    content: str


def _memory_document(scope: MemoryScope) -> dict[str, Any]:
    store = get_backend().memory.file_store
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
def get_memories() -> dict[str, Any]:
    backend = get_backend()
    project_hash_id = get_current_project_hash()
    project_path = backend.get_project_name()
    project_name = (
        "默认工作区"
        if not project_hash_id
        else Path(project_path).name or project_path
    )
    return {
        "global": _memory_document("global"),
        "project": _memory_document("project"),
        "project_hash_id": project_hash_id,
        "project_name": project_name,
        "max_chars": backend.memory.file_store.max_chars,
    }


@router.put("/api/memories/{scope}")
def save_memory(scope: MemoryScope, req: SaveMemoryReq) -> dict[str, Any]:
    try:
        get_backend().memory.file_store.write(scope, req.content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "ok", "memory": _memory_document(scope)}
