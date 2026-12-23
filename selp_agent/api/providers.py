"""Model provider configuration and optional OpenAI-compatible discovery."""

from __future__ import annotations

from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .._backend_ref import get_backend
from ..config import get_active_model, load_config_dict, get_providers, save_providers, set_active_model
from ..global_events import bus as events
from ..llm.provider import DEFAULT_MAX_TOKENS, catalog_window
from ..llm.codebuddy.session import get_session


router = APIRouter()


class ProviderModel(BaseModel):
    id: str
    name: str = ""
    context_window: int | None = Field(default=None, gt=0)


class OpenAIProvider(BaseModel):
    id: str
    type: Literal["openai"]
    name: str
    base_url: str
    api_key: str = ""
    models: list[ProviderModel]
    temperature: float = 0.7
    max_tokens: int = DEFAULT_MAX_TOKENS


class CodeBuddyProvider(BaseModel):
    id: str
    type: Literal["codebuddy"]
    name: str = "CodeBuddy"


class ActiveModel(BaseModel):
    provider_id: str
    model_id: str
    reasoning_effort: str = Field(default="high", min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_-]*$")


class SaveProvidersReq(BaseModel):
    providers: list[OpenAIProvider | CodeBuddyProvider]
    active: ActiveModel | None = None


class DiscoverReq(BaseModel):
    base_url: str
    api_key: str = ""


def _check_active(providers: list[dict[str, Any]], active: dict[str, str] | None) -> None:
    if active is None:
        return
    provider = next((item for item in providers if item["id"] == active["provider_id"]), None)
    if provider is None or not active["model_id"]:
        raise HTTPException(400, "当前模型不属于已配置的提供商")
    if provider["type"] == "openai" and active["model_id"] not in {m["id"] for m in provider["models"]}:
        raise HTTPException(400, "当前模型不在提供商的模型列表中")


@router.get("/api/providers")
def list_providers() -> dict[str, Any]:
    active = get_active_model()
    return {
        "providers": get_providers(),
        "active": {"provider_id": active[0]["id"], "model_id": active[1],
                   "reasoning_effort": (load_config_dict().get("llm", {}).get("active") or {}).get("reasoning_effort", "high")} if active else None,
    }


@router.put("/api/providers")
def save_all(req: SaveProvidersReq) -> dict[str, str]:
    providers = [item.model_dump() for item in req.providers]
    ids = [item["id"] for item in providers]
    if any(not item.strip() for item in ids) or len(ids) != len(set(ids)):
        raise HTTPException(400, "提供商 ID 必须唯一且不能为空")
    for item in providers:
        if not item["name"].strip():
            raise HTTPException(400, "提供商名称不能为空")
        if item["type"] == "openai":
            if not item["base_url"].strip():
                raise HTTPException(400, "API 地址不能为空")
            if any(m["context_window"] is not None and m["context_window"] <= item["max_tokens"] for m in item["models"]):
                raise HTTPException(400, "模型上下文窗口必须大于最大输出 tokens")
            model_ids = [model["id"].strip() for model in item["models"]]
            if any(not model_id for model_id in model_ids) or len(model_ids) != len(set(model_ids)):
                raise HTTPException(400, "模型 ID 必须唯一且不能为空")
    active = req.active.model_dump() if req.active else None
    _check_active(providers, active)
    retained_codebuddy_ids = {p["id"] for p in providers if p["type"] == "codebuddy"}
    removed_codebuddy_ids = {p["id"] for p in get_providers() if p["type"] == "codebuddy"} - retained_codebuddy_ids
    save_providers(providers, active)
    for provider_id in removed_codebuddy_ids:
        get_session(provider_id).logout()
    get_backend()._init_llm()
    events.publish("config.changed")
    return {"status": "ok"}


@router.put("/api/providers/active")
def switch_active(req: ActiveModel) -> dict[str, str]:
    _check_active(get_providers(), req.model_dump())
    set_active_model(req.provider_id, req.model_id, req.reasoning_effort)
    get_backend()._init_llm()
    events.publish("config.changed")
    return {"status": "ok"}


@router.post("/api/providers/catalog")
def discover(req: DiscoverReq) -> dict[str, Any]:
    base_url = req.base_url.strip().rstrip("/")
    if not base_url.startswith(("https://", "http://")):
        raise HTTPException(400, "API 地址必须是 HTTP 或 HTTPS")
    headers = {"Authorization": f"Bearer {req.api_key}"} if req.api_key else {}
    try:
        with httpx.Client(timeout=15) as client:
            response = client.get(f"{base_url}/models", headers=headers)
            response.raise_for_status()
            body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "无法获取模型目录；可以手动添加模型 ID") from exc
    entries = body.get("data") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        raise HTTPException(502, "模型目录格式不受支持；可以手动添加模型 ID")
    return {"models": [
        {"id": item["id"], "name": item.get("name") or item["id"], "context_window": catalog_window(item)}
        for item in entries if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
    ]}
