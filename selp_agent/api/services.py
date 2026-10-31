"""外部服务（按能力 kind 区分）的配置与启停 API。

一个 kind 对应前端一处固定 UI，配置项与启停逻辑对所有 kind 一致，
因此这里只有一套路由，不按业务各写一份。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .._backend_ref import get_backend


router = APIRouter()


class ServiceConfigReq(BaseModel):
    base_url: str | None = None
    token: str | None = None
    health_path: str | None = None
    warmup_path: str | None = None
    release_path: str | None = None
    start_command: str | None = None
    stop_command: str | None = None
    timeout: int | None = None


def _provider(kind: str):
    try:
        return get_backend().services.get(kind)
    except KeyError as exc:
        raise HTTPException(404, f"没有这个能力: {kind}") from exc


@router.get("/api/services")
def list_services() -> dict[str, Any]:
    """能力清单：前端据此知道有哪些固定 UI 槽位，Skill 据此知道能装哪些服务。"""
    return {"services": get_backend().services.describe_all()}


@router.get("/api/services/{kind}/config")
def get_service_config(kind: str) -> dict[str, Any]:
    return _provider(kind).load_config()


@router.put("/api/services/{kind}/config")
def save_service_config(kind: str, req: ServiceConfigReq) -> dict[str, Any]:
    values = {key: value for key, value in req.model_dump().items() if value is not None}
    if "base_url" in values:
        base_url = str(values["base_url"]).strip()
        if not base_url.startswith(("http://", "https://")):
            raise HTTPException(400, "服务地址必须以 http:// 或 https:// 开头")
    return _provider(kind).save_config(values)


@router.get("/api/services/{kind}/status")
def get_service_status(kind: str) -> dict[str, Any]:
    return _provider(kind).status()


@router.post("/api/services/{kind}/test")
def test_service(kind: str, req: ServiceConfigReq | None = None) -> dict[str, Any]:
    """用界面上当前填写的值探测，不必先保存。"""
    values = req.model_dump() if req else {}
    return _provider(kind).probe_with({key: value for key, value in values.items() if value is not None})


@router.post("/api/services/{kind}/start")
def start_service(kind: str) -> dict[str, Any]:
    try:
        return _provider(kind).start()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/services/{kind}/stop")
def stop_service(kind: str) -> dict[str, Any]:
    try:
        return _provider(kind).stop()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/services/{kind}/warmup")
def warmup_service(kind: str) -> dict[str, Any]:
    """让服务准备好干活（加载模型），耗时由服务实现决定。"""
    return _provider(kind).warmup()


@router.post("/api/services/{kind}/release")
def release_service(kind: str) -> dict[str, Any]:
    """让服务释放资源（卸模型），进程保留。"""
    return _provider(kind).release()
