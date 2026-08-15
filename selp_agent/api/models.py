"""模型配置 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import (
    generate_model_id,
    get_active_model,
    get_models,
    save_models,
    set_active_model,
)
from .._backend_ref import get_backend


router = APIRouter()


class SaveModelsReq(BaseModel):
    models: list[dict[str, Any]]
    active_id: str | None = None


class SwitchModelReq(BaseModel):
    model_id: str


@router.get("/api/models")
def list_models() -> dict[str, Any]:
    return {"models": get_models()}


@router.get("/api/models/active")
def get_active() -> dict[str, Any] | None:
    return get_active_model()


@router.post("/api/models/generate-id")
def gen_id() -> dict[str, str]:
    return {"id": generate_model_id()}


@router.put("/api/models")
def save_all(req: SaveModelsReq) -> dict[str, Any]:
    save_models(req.models, req.active_id)
    try:
        b = get_backend()
        b._init_llm()
    except HTTPException:
        pass
    return {"status": "ok"}


@router.put("/api/models/active")
def switch_active(req: SwitchModelReq) -> dict[str, Any]:
    if not req.model_id:
        raise HTTPException(400, "model_id 不能为空")
    set_active_model(req.model_id)
    try:
        b = get_backend()
        b._init_llm()
    except HTTPException:
        pass
    return {"status": "ok"}
