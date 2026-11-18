"""通用设置 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import get_compaction_settings, get_ui_settings, load_config_dict, save_config_dict
from ..config import DATABASE_PATH
from .._backend_ref import get_backend
from ..global_events import bus as events


router = APIRouter()


class SaveConfigReq(BaseModel):
    agent: dict[str, Any] | None = None
    memory: dict[str, Any] | None = None
    ui: dict[str, Any] | None = None


@router.get("/api/config")
def get_config() -> dict[str, Any]:
    cfg = load_config_dict()
    compact_threshold, keep_tokens = get_compaction_settings(cfg.get("memory"))
    return {
        "agent": cfg.get("agent", {}),
        "ui": get_ui_settings(cfg.get("ui")),
        "memory": {
            **cfg.get("memory", {}),
            "compact_threshold": compact_threshold,
            "keep_tokens": keep_tokens,
            "db_path": str(DATABASE_PATH),
        },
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
        compact_threshold, keep_tokens = get_compaction_settings(cfg["memory"])
        cfg["memory"]["compact_threshold"] = compact_threshold
        cfg["memory"]["keep_tokens"] = keep_tokens
        cfg["memory"]["db_path"] = str(DATABASE_PATH)
        if b:
            b.memory_config = cfg["memory"]
    if req.ui is not None:
        cfg.setdefault("ui", {})
        cfg["ui"].update(req.ui)
        cfg["ui"] = get_ui_settings(cfg["ui"])
    save_config_dict(cfg)
    events.publish("config.changed")
    compact_threshold, keep_tokens = get_compaction_settings(cfg.get("memory"))
    return {"status": "ok", "config": {
        "agent": cfg.get("agent", {}),
        "ui": get_ui_settings(cfg.get("ui")),
        "memory": {
            **cfg.get("memory", {}),
            "compact_threshold": compact_threshold,
            "keep_tokens": keep_tokens,
            "db_path": str(DATABASE_PATH),
        },
    }}
