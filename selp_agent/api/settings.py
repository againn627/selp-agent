"""通用设置 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import load_config_dict, save_config_dict
from ..config import DATABASE_PATH
from .._backend_ref import get_backend


router = APIRouter()


class SaveConfigReq(BaseModel):
    agent: dict[str, Any] | None = None
    memory: dict[str, Any] | None = None


@router.get("/api/config")
def get_config() -> dict[str, Any]:
    cfg = load_config_dict()
    return {
        "agent": cfg.get("agent", {}),
        "memory": {**cfg.get("memory", {}), "db_path": str(DATABASE_PATH)},
    }


@router.put("/api/config")
def save_config(req: SaveConfigReq) -> dict[str, Any]:
    cfg = load_config_dict()
    cfg.pop("current_project", None)
    try:
        b = get_backend()
    except HTTPException:
        b = None

    if req.agent is not None:
        cfg.setdefault("agent", {})
        cfg["agent"].update(req.agent)
        if b:
            b.agent_config = cfg["agent"]
    if req.memory is not None:
        cfg.setdefault("memory", {})
        cfg["memory"].update(req.memory)
        cfg["memory"]["db_path"] = str(DATABASE_PATH)
        if b:
            b.memory_config = cfg["memory"]
    save_config_dict(cfg)
    return {"status": "ok", "config": {
        "agent": cfg.get("agent", {}),
        "memory": {**cfg.get("memory", {}), "db_path": str(DATABASE_PATH)},
    }}
