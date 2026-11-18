"""远程访问 HTTP 路由。

- /remote/auth/*  唯一的鉴权入口：访问码换发短期令牌（手机端用）。
- /api/events     全局状态事件流；/api/sessions/{id}/stream 运行事件流。
  这两条 SSE 挂在 /api/* 下，由 server.py 统一鉴权中间件守护（browser token
  或远程令牌任一有效即可），桌面端与手机端共用同一套接口。
- /api/remote/*   桌面端设置菜单（browser token 中间件鉴权）。

业务能力一律复用现有 api 层函数，不再维护 /remote/* 的业务副本。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import auth
from . import state as listen_state
from .event_hub import hub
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


@events_router.get("/sessions/{session_id}/stream")
async def session_stream(session_id: str) -> StreamingResponse:
    """运行事件流：只推订阅建立之后的新事件，不补历史。

    重连流程：先连本端点建订阅，再拉 messages 历史，按 message_id 去重。
    """
    backend = get_backend()
    loop = asyncio.get_running_loop()

    q = hub.subscribe(session_id)
    # run 未运行则直接结束流，App 以拉到的历史为准。
    if not backend.run_manager.is_running(session_id):
        hub.unsubscribe(session_id, q)
        return StreamingResponse(
            _single_event(loop, {"type": "run_ended"}),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def event_stream():
        try:
            while True:
                event = await loop.run_in_executor(None, q.get)
                if event is None:
                    break
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
                if event.get("type") in ("finished", "error", "cancelled"):
                    break
        except asyncio.CancelledError:
            raise
        finally:
            hub.unsubscribe(session_id, q)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _single_event(loop: asyncio.AbstractEventLoop, event: dict[str, Any]):
    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")


# ── /api/remote/* 桌面端管理（browser token 中间件鉴权）──

@admin_router.get("/config")
def admin_get_config() -> dict[str, Any]:
    return auth.get_config()


def _tailscale_ipv4() -> str:
    """探测本机 Tailscale IPv4；找不到返回空串。带超时，失败静默。"""
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    if not os.path.exists(exe):
        return ""
    try:
        result = subprocess.run(
            [exe, "ip", "-4"], capture_output=True, text=True, timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("100."):
                return line
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _access_address(port: int) -> tuple[str, bool]:
    """返回 (访问地址, 是否真实探测到 Tailscale)。"""
    ip = _tailscale_ipv4()
    if ip:
        return f"http://{ip}:{port}", True
    return f"http://电脑的Tailscale地址:{port}", False


@admin_router.get("/status")
def admin_status() -> dict[str, Any]:
    """远程访问生效状态：供设置页判断是否需重启、展示访问地址。

    effectively_listening 只做本地可靠判断（进程当前是否绑定所有网卡），
    不做外网探测。needs_restart = 配置期望与当前实际不一致。
    """
    config = auth.get_config()
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    expected_all = bool(config.get("enabled"))
    effective_all = listen_state.is_listening_all()
    address, detected = _access_address(port)
    return {
        **config,
        "listen_all": expected_all,
        "effectively_listening": effective_all,
        "needs_restart": expected_all != effective_all,
        "port": port,
        "access_address": address,
        "tailscale_detected": detected,
    }


@admin_router.get("/access-address")
def admin_access_address() -> dict[str, Any]:
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    address, detected = _access_address(port)
    return {"address": address, "tailscale_detected": detected, "port": port}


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
    auth.set_enabled(req.enabled)
    return auth.get_config()


@admin_router.put("/ttl")
def admin_set_ttl(req: TtlReq) -> dict[str, Any]:
    auth.set_ttl(req.hours)
    return auth.get_config()
