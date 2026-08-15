"""Skill 管理 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from .._backend_ref import get_backend


router = APIRouter()


@router.get("/api/skills")
def list_skills() -> dict[str, Any]:
    b = get_backend()
    return {"skills": b.memory.list_skills()}


@router.get("/api/skills/{name}")
def get_skill(name: str) -> dict[str, Any] | None:
    b = get_backend()
    info = b.memory.get_skill_info(name)
    if info is None:
        raise HTTPException(404, "Skill 不存在")
    return info


@router.delete("/api/skills/{name}")
def delete_skill(name: str) -> dict[str, Any]:
    b = get_backend()
    ok = b.memory.delete_skill(name)
    if not ok:
        raise HTTPException(404, "Skill 不存在")
    return {"status": "ok"}
