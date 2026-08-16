"""Skill 管理 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .._backend_ref import get_backend


router = APIRouter()


class SetSkillEnabledReq(BaseModel):
    enabled: bool


@router.get("/api/skills")
def list_skills() -> dict[str, Any]:
    b = get_backend()
    return {"skills": b.memory.list_skills()}


@router.get("/api/skills/{name}")
def get_skill(name: str) -> dict[str, Any] | None:
    b = get_backend()
    info = b.memory.skill_store.get_by_name(name)
    if info is None:
        raise HTTPException(404, "Skill 不存在")
    return info


@router.put("/api/skills/{name}/enabled")
def set_skill_enabled(name: str, req: SetSkillEnabledReq) -> dict[str, Any]:
    b = get_backend()
    ok = b.memory.set_skill_enabled(name, req.enabled)
    if not ok:
        raise HTTPException(404, "Skill 不存在")
    return {"status": "ok", "enabled": req.enabled}


@router.delete("/api/skills/{name}")
def delete_skill(name: str) -> dict[str, Any]:
    b = get_backend()
    ok = b.memory.delete_skill(name)
    if not ok:
        raise HTTPException(404, "Skill 不存在")
    return {"status": "ok"}
