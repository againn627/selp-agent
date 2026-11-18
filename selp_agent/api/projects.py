"""Project metadata and visibility API."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .._backend_ref import get_backend
from ..config import USER_DATA_DIR, _hash_path, get_project_dir
from ..global_events import bus as events
from ..tools.shell import shared_background_processes


router = APIRouter()


class UpsertProjectReq(BaseModel):
    hash_id: str | None = None
    name: str | None = None
    path: str
    auxiliary_paths: list[str] = Field(default_factory=list)


class SetVisibilityReq(BaseModel):
    enabled: bool


class SetProjectOrderReq(BaseModel):
    project_ids: list[str]


def _normalized_paths(paths: list[str]) -> list[str]:
    result: list[str] = []
    for raw in paths:
        value = raw.strip()
        if not value:
            continue
        resolved = str(Path(value).expanduser().resolve())
        if not Path(resolved).is_dir():
            raise HTTPException(400, f"项目目录不存在: {resolved}")
        if resolved not in result:
            result.append(resolved)
    return result


@router.get("/api/projects")
def list_all() -> dict[str, Any]:
    return {"projects": get_backend().store.projects.list_all()}


@router.put("/api/projects/order")
def set_order(req: SetProjectOrderReq) -> dict[str, str]:
    try:
        get_backend().store.projects.set_order(req.project_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    events.publish("project.reordered")
    return {"status": "ok"}


@router.get("/api/projects/{project_id}")
def get_one(project_id: str) -> dict[str, Any]:
    project = get_backend().store.projects.get(project_id)
    if not project:
        raise HTTPException(404, "项目不存在")
    return project


@router.put("/api/projects")
def upsert(req: UpsertProjectReq) -> dict[str, Any]:
    paths = _normalized_paths([req.path, *req.auxiliary_paths])
    if not paths:
        raise HTTPException(400, "至少需要一个项目目录")
    project_id = req.hash_id or _hash_path(paths[0])
    name = (req.name or "").strip() or Path(paths[0]).name or paths[0]
    project = get_backend().store.projects.upsert(project_id, name, paths[0], paths[1:])
    events.publish("project.changed", project_id=project_id)
    return {"hash_id": project_id, "status": "ok", "project": project}


@router.put("/api/projects/{project_id}/enabled")
def set_enabled(project_id: str, req: SetVisibilityReq) -> dict[str, Any]:
    if not get_backend().store.projects.set_enabled(project_id, req.enabled):
        raise HTTPException(404, "项目不存在")
    events.publish("project.changed", project_id=project_id)
    return {"status": "ok", "enabled": req.enabled}


@router.delete("/api/projects/{project_id}")
def delete_one(project_id: str) -> dict[str, Any]:
    if project_id == "default":
        raise HTTPException(400, "不能删除默认工作区")
    backend = get_backend()
    if not backend.store.projects.get(project_id):
        raise HTTPException(404, "项目不存在")

    sessions = backend.store.sessions.list_sessions(limit=100000, project_id=project_id, archived=None)
    if not backend.run_manager.cancel_project(project_id):
        raise HTTPException(409, "项目仍有任务无法停止，请稍后重试")
    shared_background_processes.stop_project(project_id)
    if not backend.store.projects.delete(project_id):
        raise HTTPException(404, "项目不存在")

    for session in sessions:
        shutil.rmtree(USER_DATA_DIR / "tool_results" / session["id"], ignore_errors=True)
    shutil.rmtree(get_project_dir(project_id), ignore_errors=True)
    events.publish("project.deleted", project_id=project_id)
    return {"status": "ok"}


@router.post("/api/projects/hash")
def hash_path(req: UpsertProjectReq) -> dict[str, str]:
    return {"hash_id": _hash_path(req.path)}
