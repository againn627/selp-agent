"""Project metadata and visibility API."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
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


def _windows_drives() -> list[str]:
    """列出本机存在的盘符（如 C:\\、D:\\）；非 Windows 返回空。"""
    if os.name != "nt":
        return []
    drives: list[str] = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        drive = f"{letter}:\\"
        if Path(drive).exists():
            drives.append(drive)
    return drives


@router.get("/api/fs/list")
def fs_list(path: str = Query(default=""), include_files: bool = Query(default=False)) -> dict[str, Any]:
    """只读列出电脑上的目录，供手机端浏览选择项目目录或电脑文件。

    path 为空时返回盘符与常用位置；否则列出该目录下的子目录，
    include_files=True 时额外列出文件（供选电脑文件作为附件）。
    只做 scandir / is_dir / stat，不返回文件内容，不做任何写操作。
    权限边界与其余 /api/* 一致（统一鉴权中间件守护），不引入新的越权面。
    """
    raw = (path or "").strip()

    # 根视图：盘符 + 常用位置。
    if not raw:
        home = str(Path.home().resolve())
        quick: list[dict[str, str]] = [{"name": "用户主目录", "path": home}]
        data_dir = str(USER_DATA_DIR.resolve())
        if data_dir not in [item["path"] for item in quick]:
            quick.append({"name": "Selp 数据目录", "path": data_dir})
        return {
            "path": "",
            "parent": None,
            "entries": [],
            "drives": _windows_drives(),
            "quick": quick,
        }

    try:
        resolved_path = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise HTTPException(400, f"无效路径: {exc}") from exc
    if not resolved_path.is_dir():
        raise HTTPException(400, f"目录不存在: {resolved_path}")

    entries: list[dict[str, Any]] = []
    try:
        with os.scandir(resolved_path) as it:
            for item in it:
                try:
                    is_dir = item.is_dir(follow_symlinks=False)
                    if not is_dir and not include_files:
                        continue
                    if not is_dir and not item.is_file(follow_symlinks=False):
                        continue
                    entries.append({
                        "name": item.name,
                        "path": str(Path(item.path).resolve()),
                        "type": "directory" if is_dir else "file",
                    })
                except OSError:
                    continue
    except OSError as exc:
        raise HTTPException(400, f"无法读取目录: {exc}") from exc
    entries.sort(key=lambda e: (e["type"] != "directory", e["name"].lower()))

    parent_path = resolved_path.parent
    # 盘符根目录（C:\）的 parent 是自身，此时没有上级。
    parent = None if parent_path == resolved_path else str(parent_path)
    return {
        "path": str(resolved_path),
        "parent": parent,
        "entries": entries,
        "drives": [],
        "quick": [],
    }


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
