"""远程访问 HTTP 路由。

- /remote/auth/*  唯一的鉴权入口：访问码换发短期令牌（手机端用）。
- /api/events     全局状态事件流；/api/sessions/{id}/sync 可恢复会话事件流。
  这两条 SSE 挂在 /api/* 下，由 server.py 统一鉴权中间件守护（browser token
  或远程令牌任一有效即可），桌面端与手机端共用同一套接口。
- /api/remote/*   桌面端设置菜单（browser token 中间件鉴权）。

公网地址由用户在设置页配置（或环境变量 SELPA_PUBLIC_URL 设默认），项目不
绑定任何穿透工具、不内置域名；鉴权、令牌、二维码、SSE 全部复用同一套接口。
"""
from __future__ import annotations

import asyncio
import json
import os
import ssl
import time
import urllib.request
from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import auth
from . import state as listen_state
from .. import global_events
from .._backend_ref import get_backend

remote_router = APIRouter(prefix="/remote", tags=["remote"])
admin_router = APIRouter(prefix="/api/remote", tags=["remote-admin"])
events_router = APIRouter(prefix="/api", tags=["events"])


# ── 请求模型 ──────────────────────────────────────

class LoginReq(BaseModel):
    access_code: str


class AccessCodeReq(BaseModel):
    code: str


class EnabledReq(BaseModel):
    enabled: bool


class TtlReq(BaseModel):
    hours: int


class PublicUrlReq(BaseModel):
    url: str


# ── /remote/auth/* 唯一鉴权入口 ───────────────────

@remote_router.post("/auth/login")
def login(req: LoginReq, request: Request) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    token, expires_at = auth.login(req.access_code, client_ip)
    return {"token": token, "expires_at": expires_at}


@remote_router.get("/auth/verify")
def verify(authorization: str = Header(default="")) -> dict[str, Any]:
    token = auth.token_from_header(authorization)
    return {"valid": bool(token) and auth.verify_token(token)}


# ── 通用 SSE：挂在 /api/*，由统一鉴权中间件守护，两端共用 ──

@events_router.get("/events")
async def global_event_stream(after: int = Query(0, ge=0)) -> StreamingResponse:
    """全局状态事件流：只推“某物变了”的通知，客户端收到后自行重拉。

    断线重连带 after=<最后收到的 id>，从环形缓存补发；缺口过大时先发 resync，
    客户端据此全量重拉。
    """
    loop = asyncio.get_running_loop()
    needs_resync, replay, q = global_events.bus.subscribe(after)

    async def event_stream():
        try:
            if needs_resync:
                yield f"data: {json.dumps({'type': 'resync'}, ensure_ascii=False)}\n\n".encode("utf-8")
            for event in replay:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
            while True:
                event = await loop.run_in_executor(None, q.get)
                if event is None:
                    break
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
        except asyncio.CancelledError:
            raise
        finally:
            global_events.bus.unsubscribe(q)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@events_router.get("/sessions/{session_id}/sync")
async def session_sync(session_id: str, request: Request, after: int | None = Query(None, ge=0)) -> StreamingResponse:
    """One continuous protocol for both clients, including idle sessions and replay."""
    backend = get_backend()
    store = backend.store
    if not store.sessions.get_session(session_id):
        from fastapi import HTTPException
        raise HTTPException(404, "会话不存在")

    def snapshot():
        from ..api.messages import get_messages
        # The process-wide DB lock covers messages, sub-messages, runs and cursor.
        with store._lock:
            data = get_messages(session_id, limit=500, turns=20, before_id=None, after_id=None)
            return {"type": "snapshot", **data, "seq": store.sync.head(session_id),
                    "turns": store.sessions.get_user_turns(session_id),
                    "signals": [json.loads(row[0]) for row in store.fetchall("SELECT payload FROM session_sync_state WHERE session_id=?", (session_id,))]}

    async def stream():
        cursor = after
        loop = asyncio.get_running_loop()
        wake = store.sync.subscribe(loop)
        last_sent = loop.time()
        try:
            while not await request.is_disconnected():
                if cursor is None:
                    data = snapshot()
                    cursor = data["seq"]
                    last_sent = loop.time()
                    yield f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
                # Clear BEFORE reading. A mutation committed after this read wakes
                # the wait; one committed before it is already in the replay batch.
                wake.clear()
                batch = store.sync.read(session_id, cursor)
                if (batch and batch[0]["seq"] != cursor + 1) or (not batch and store.sync.head(session_id) != cursor):
                    cursor = None
                    continue
                if not batch:
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=max(.001, 10 - (loop.time() - last_sent)))
                    except asyncio.TimeoutError:
                        last_sent = loop.time()
                        yield ": heartbeat\n\n"
                    continue
                for event in batch:
                    if event["type"] == "reset":
                        cursor = None
                        break
                    cursor = event["seq"]
                    last_sent = loop.time()
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            store.sync.unsubscribe(loop, wake)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


# ── /api/remote/* 桌面端管理（browser token 中间件鉴权）──

@admin_router.get("/config")
def admin_get_config() -> dict[str, Any]:
    return auth.get_config()


def _check_public_url(url: str) -> dict[str, Any]:
    """从本机探测公网地址是否可达且返回 2xx/3xx。

    跨境穿透链路（如樱花境外节点）偶发 TLS 握手中断或 502，单次探测容易误报，
    因此最多尝试 3 次、每次间隔短暂退避，任一次成功即视为可达；全部失败才返回
    最后一次错误。网络探测异常一律不抛给前端。
    """
    if not url:
        return {"ok": False, "error": "尚未配置公网地址"}
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "selp-remote-check/1"})
    last_error = "未知原因"
    for attempt in range(3):
        if attempt:
            time.sleep(0.6 * attempt)  # 0.6s / 1.2s 退避，避开瞬时抖动
        try:
            with urllib.request.urlopen(req, timeout=4, context=ctx) as resp:
                code = int(resp.status)
                if 200 <= code < 400:
                    return {"ok": True, "status": code}
                last_error = f"HTTP {code}"
        except Exception as exc:  # 单次失败重试，不抛给前端
            last_error = str(exc) or exc.__class__.__name__
    return {"ok": False, "error": last_error}


def _access_state(port: int) -> dict[str, Any]:
    """集中计算公网访问地址与状态，供 status / pairing / access-address 共用。

    公网地址来自用户在设置页配置（或环境变量默认），项目不绑定任何穿透工具、
    不内置任何域名；地址配置了 https 且访问码可用即视为 https_enabled。
    """
    url = auth.get_public_url()
    https = bool(url) and url.startswith("https://")
    config = auth.get_config()
    return {
        "access_address": url,
        "https_enabled": https,
        "has_access_code": bool(config.get("has_access_code")),
        "public_url": url,
    }


@admin_router.get("/status")
def admin_status() -> dict[str, Any]:
    """远程访问生效状态：供设置页判断是否需重启、展示访问地址。

    effectively_listening 只做本地可靠判断（进程当前是否绑定所有网卡），
    不做外网探测。needs_restart = 配置期望与当前实际不一致。
    """
    config = auth.get_config()
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    access = _access_state(port)
    return {
        **config,
        "listen_all": bool(config.get("enabled")),
        "effectively_listening": listen_state.is_listening_all(),
        "needs_restart": False,
        "port": port,
        **access,
    }


@admin_router.get("/pairing")
def admin_pairing() -> dict[str, Any]:
    """返回生成配对二维码所需的明文访问码与 HTTPS 地址。

    该接口挂在 /api/remote/* 下，由 browser token 中间件守护，只有本机桌面端能调用。
    没有访问码或 HTTPS 未生效时返回空 code，前端据此隐藏二维码。
    """
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    state = _access_state(port)
    code = auth.get_code() if state["https_enabled"] else ""
    return {
        "code": code,
        "address": state["access_address"] if code else "",
        "https_enabled": state["https_enabled"],
    }


@admin_router.get("/access-address")
def admin_access_address() -> dict[str, Any]:
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    state = _access_state(port)
    return {"address": state["access_address"], "port": port, **state}


@admin_router.post("/access-code")
def admin_generate_code() -> dict[str, Any]:
    code = auth.generate_code()
    return {"code": code, **auth.get_config()}


@admin_router.put("/access-code")
def admin_set_code(req: AccessCodeReq) -> dict[str, Any]:
    auth.set_code(req.code)
    return auth.get_config()


@admin_router.delete("/access-code")
def admin_clear_code() -> dict[str, Any]:
    auth.clear_code()
    return auth.get_config()


@admin_router.put("/enabled")
def admin_set_enabled(req: EnabledReq) -> dict[str, Any]:
    """开关远程访问：立即生效，不依赖任何穿透工具。"""
    auth.set_enabled(req.enabled)
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    return {**auth.get_config(), "port": port, **_access_state(port)}


@admin_router.put("/public-url")
def admin_set_public_url(req: PublicUrlReq) -> dict[str, Any]:
    """设置/清除公网 HTTPS 地址（谁部署谁配置，留空回退环境变量默认）。"""
    auth.set_public_url(req.url)
    return auth.get_config()


@admin_router.post("/public-url/check")
def admin_check_public_url() -> dict[str, Any]:
    """探测当前公网地址是否可达，供设置页「检测」按钮使用。"""
    return _check_public_url(auth.get_public_url())


@admin_router.put("/ttl")
def admin_set_ttl(req: TtlReq) -> dict[str, Any]:
    auth.set_ttl(req.hours)
    return auth.get_config()
