"""项目档案 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..config import (
    delete_project as _delete_project,
    get_current_project_hash,
    get_project_dir,
    get_work_dir_str,
    list_projects,
    load_project_config,
    save_project_config,
    _hash_path,
)
from .._backend_ref import get_backend


router = APIRouter()


class UpsertProjectReq(BaseModel):
    hash_id: str | None = None
    path: str
    auxiliary_paths: list[str] = Field(default_factory=list)


class SwitchProjectReq(BaseModel):
    hash_id: str


class HashPathReq(BaseModel):
    path: str


@router.get("/api/projects")
def list_all() -> dict[str, Any]:
    return {
        "projects": list_projects(),
        "current": get_current_project_hash(),
    }


@router.get("/api/projects/current")
def get_current() -> dict[str, Any]:
    hash_id = get_current_project_hash()
    return {
        "hash_id": hash_id,
        "config": load_project_config(hash_id) if hash_id else {"path": "", "auxiliary_paths": []},
        "work_dir": get_work_dir_str(),
    }


@router.get("/api/projects/{hash_id}")
def get_one(hash_id: str) -> dict[str, Any]:
    cfg = load_project_config(hash_id)
    if not cfg.get("path"):
        if not (hash_id == "" or get_project_dir(hash_id).exists()):
            raise HTTPException(404, "项目不存在")
    return {"hash_id": hash_id, **cfg}


@router.put("/api/projects")
def upsert(req: UpsertProjectReq) -> dict[str, Any]:
    from pathlib import Path

    paths = [req.path, *req.auxiliary_paths]
    normalized: list[str] = []
    for item in paths:
        value = item.strip()
        if not value:
            continue
        resolved = Path(value).expanduser().resolve()
        if not resolved.is_dir():
            raise HTTPException(400, f"项目目录不存在: {resolved}")
        resolved_value = str(resolved)
        if resolved_value not in normalized:
            normalized.append(resolved_value)
    if not normalized:
        raise HTTPException(400, "至少需要一个项目目录")

    hash_id = req.hash_id or _hash_path(normalized[0])
    save_project_config(hash_id, {"path": normalized[0], "auxiliary_paths": normalized[1:]})
    return {"hash_id": hash_id, "status": "ok"}


@router.delete("/api/projects/{hash_id}")
def delete_one(hash_id: str) -> dict[str, Any]:
    if not hash_id:
        raise HTTPException(400, "不能删除默认工作区")
    try:
        b = get_backend()
        if hash_id == get_current_project_hash():
            b.switch_project("")
    except HTTPException:
        pass
    _delete_project(hash_id)
    return {"status": "ok"}


@router.post("/api/projects/switch")
def switch_project(req: SwitchProjectReq) -> dict[str, Any]:
    b = get_backend()
    return b.switch_project(req.hash_id)


@router.post("/api/projects/hash")
def hash_path(req: HashPathReq) -> dict[str, str]:
    return {"hash_id": _hash_path(req.path)}
