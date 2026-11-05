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
    expected_revision: str | None = None


class SaveProgressReq(BaseModel):
    title: str
    body: str
    keywords: list[str] = []
    prev_id: str = ""


class ReconnectProgressReq(BaseModel):
    prev_id: str = ""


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
        store.write(scope, req.content, expected_revision=req.expected_revision)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "ok", "memory": _memory_document(store, scope)}


@router.get("/api/progress-memories")
def list_progress_memories(query: str = "", offset: int = 0, limit: int = 100,
                           project_id: str = "", since: str = "", until: str = "") -> dict[str, Any]:
    progress = get_backend().progress
    size = min(max(limit, 1), 200)
    try:
        result = progress.search(query, limit=size, project_id=project_id, since=since, until=until,
                                 offset=max(offset, 0), page=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"items": result["items"], "total": result["total"]}


@router.get("/api/progress-memories/{progress_id}")
def get_progress_memory(progress_id: str) -> dict[str, Any]:
    progress = get_backend().progress
    try:
        item = progress.get(progress_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if item is None:
        raise HTTPException(404, "进展记忆不存在")
    item["next_ids"] = progress.next_ids(progress_id)
    item["thread"] = progress.thread_index(item)
    return item


@router.get("/api/progress-memories/{progress_id}/thread")
def get_progress_thread(progress_id: str, limit: int = 40) -> dict[str, Any]:
    try:
        return get_backend().progress.thread(progress_id, limit)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/api/progress-memories")
def create_progress_memory(req: SaveProgressReq) -> dict[str, Any]:
    try:
        return get_backend().progress.append(req.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.put("/api/progress-memories/{progress_id}")
def save_progress_memory(progress_id: str, req: SaveProgressReq) -> dict[str, Any]:
    try:
        return get_backend().progress.update(progress_id, req.model_dump())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.put("/api/progress-memories/{progress_id}/reconnect")
def reconnect_progress_memory(progress_id: str, req: ReconnectProgressReq) -> dict[str, Any]:
    try:
        return get_backend().progress.reconnect(progress_id, req.prev_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/api/progress-memories/{progress_id}")
def delete_progress_memory(progress_id: str) -> dict[str, str]:
    try:
        deleted = get_backend().progress.delete(progress_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "进展记忆不存在")
    return {"status": "ok"}


@router.get("/api/sessions/{session_id}/memory-jobs")
def memory_job_notifications(session_id: str, after: float = 0) -> dict[str, Any]:
    backend = get_backend()
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    return backend.memory_jobs.notifications(session_id, after)


@router.get("/api/memory-jobs")
def list_memory_jobs(offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)) -> dict[str, Any]:
    return {"jobs": get_backend().memory_jobs.list_records(offset, limit)}


@router.get("/api/memory-jobs/{job_id}")
def get_memory_job(job_id: str) -> dict[str, Any]:
    record = get_backend().memory_jobs.get_record(job_id)
    if not record:
        raise HTTPException(404, "记忆任务不存在")
    return record


@router.get("/api/memory-jobs/{job_id}/steps")
def memory_job_steps(job_id: str, after: int = Query(0, ge=0),
                     limit: int = Query(100, ge=1, le=200)) -> dict[str, Any]:
    backend = get_backend()
    if not backend.store.fetchone("SELECT id FROM memory_jobs WHERE id = ?", (job_id,)):
        raise HTTPException(404, "记忆任务不存在")
    return {"steps": backend.memory_jobs.record_steps(job_id, after, limit)}
