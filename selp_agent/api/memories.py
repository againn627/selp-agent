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


class SaveEventReq(BaseModel):
    title: str
    body: str
    keywords: list[str] = []
    prev_id: str = ""


class ReconnectEventReq(BaseModel):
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


@router.get("/api/event-memories")
def list_event_memories(query: str = "", offset: int = 0, limit: int = 100,
                           project_id: str = "", since: str = "", until: str = "") -> dict[str, Any]:
    events = get_backend().events
    size = min(max(limit, 1), 200)
    try:
        result = events.search(query, limit=size, project_id=project_id, since=since, until=until,
                                 offset=max(offset, 0), page=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"items": result["items"], "total": result["total"]}


@router.get("/api/event-memories/{event_id}")
def get_event_memory(event_id: str) -> dict[str, Any]:
    events = get_backend().events
    try:
        item = events.get(event_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if item is None:
        raise HTTPException(404, "事件记忆不存在")
    item["next_ids"] = events.next_ids(event_id)
    item["thread"] = events.thread_index(item)
    return item


@router.get("/api/event-memories/{event_id}/thread")
def get_event_thread(event_id: str, limit: int = 40) -> dict[str, Any]:
    try:
        return get_backend().events.thread(event_id, limit)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/api/event-memories")
def create_event_memory(req: SaveEventReq) -> dict[str, Any]:
    try:
        return get_backend().events.append(req.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.put("/api/event-memories/{event_id}")
def save_event_memory(event_id: str, req: SaveEventReq) -> dict[str, Any]:
    try:
        return get_backend().events.update(event_id, req.model_dump())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.put("/api/event-memories/{event_id}/reconnect")
def reconnect_event_memory(event_id: str, req: ReconnectEventReq) -> dict[str, Any]:
    try:
        return get_backend().events.reconnect(event_id, req.prev_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/api/event-memories/{event_id}")
def delete_event_memory(event_id: str) -> dict[str, str]:
    try:
        deleted = get_backend().events.delete(event_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "事件记忆不存在")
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
