"""远程访问 HTTP 路由。

两类路由：
- /remote/*     手机端，用访问码换发的短期令牌鉴权（require_token 依赖）
- /api/remote/* 桌面端设置菜单，沿用 server.py 全局 browser token 中间件鉴权

业务能力一律复用现有 api 层函数，不重复实现；事件流走 event_hub 订阅。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import auth
from . import state as listen_state
from .event_hub import hub
from .._backend_ref import get_backend
from ..agent_runtime import RunManager
from ..api import chat as chat_api
from ..api import messages as messages_api
from ..api import projects as projects_api
from ..api import providers as providers_api
from ..api import sessions as sessions_api
from ..api import settings as settings_api

remote_router = APIRouter(prefix="/remote", tags=["remote"])
admin_router = APIRouter(prefix="/api/remote", tags=["remote-admin"])


# ── 依赖：令牌鉴权 ─────────────────────────────────

def require_token(authorization: str = Header(default="")) -> None:
    token = auth.token_from_header(authorization)
    if not token or not auth.verify_token(token):
        raise HTTPException(401, "令牌无效或已过期，请重新输入访问码")


# ── 请求模型 ──────────────────────────────────────

class LoginReq(BaseModel):
    access_code: str


class AccessCodeReq(BaseModel):
    code: str


class EnabledReq(BaseModel):
    enabled: bool


class TtlReq(BaseModel):
    hours: int


# ── /remote/* 手机端鉴权 ──────────────────────────

@remote_router.post("/auth/login")
def login(req: LoginReq, request: Request) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    token, expires_at = auth.login(req.access_code, client_ip)
    return {"token": token, "expires_at": expires_at}


@remote_router.get("/auth/verify")
def verify(authorization: str = Header(default="")) -> dict[str, Any]:
    token = auth.token_from_header(authorization)
    return {"valid": bool(token) and auth.verify_token(token)}


# ── /remote/* 手机端业务（令牌鉴权）────────────────

@remote_router.get("/projects", dependencies=[Depends(require_token)])
def remote_projects() -> dict[str, Any]:
    return projects_api.list_all()


@remote_router.get("/sessions", dependencies=[Depends(require_token)])
def remote_sessions(
    limit: int = Query(500, ge=1, le=2000),
    project_id: str | None = None,
) -> dict[str, Any]:
    return sessions_api.list_sessions(limit=limit, project_id=project_id)


@remote_router.post("/sessions", dependencies=[Depends(require_token)])
def remote_create_session(req: sessions_api.CreateSessionReq) -> dict[str, Any]:
    return sessions_api.create_session(req)


@remote_router.post("/sessions/{session_id}/title/generate", dependencies=[Depends(require_token)])
def remote_generate_title(session_id: str, req: sessions_api.GenerateTitleReq) -> dict[str, Any]:
    """首条消息后自动生成会话标题，与桌面端 /api/.../title/generate 同一实现。"""
    return sessions_api.generate_session_title(session_id, req)


@remote_router.post("/sessions/{session_id}/messages", dependencies=[Depends(require_token)])
async def remote_send_message(session_id: str, req: chat_api.SendMessageReq) -> StreamingResponse:
    """发任务，返回 SSE；事件同时推给 event_hub 供重连订阅。"""
    return await chat_api.send_message(session_id, req)


@remote_router.get("/sessions/{session_id}/messages", dependencies=[Depends(require_token)])
def remote_get_messages(
    session_id: str,
    turns: int = Query(5, ge=1, le=20),
    limit: int = Query(200, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
) -> dict[str, Any]:
    return messages_api.get_messages(session_id, turns=turns, limit=limit, before_id=before_id)


@remote_router.get("/sessions/{session_id}/turns", dependencies=[Depends(require_token)])
def remote_get_turns(session_id: str) -> dict[str, Any]:
    return messages_api.get_turns(session_id)


@remote_router.post("/sessions/{session_id}/cancel", dependencies=[Depends(require_token)])
def remote_cancel(session_id: str) -> dict[str, Any]:
    return chat_api.cancel_session(session_id)


@remote_router.post("/sessions/{session_id}/supplement", dependencies=[Depends(require_token)])
def remote_supplement(session_id: str, req: chat_api.SupplementReq) -> dict[str, Any]:
    return chat_api.supplement_message(session_id, req)


@remote_router.get("/sessions/{session_id}/stream", dependencies=[Depends(require_token)])
async def remote_stream(session_id: str) -> StreamingResponse:
    """SSE 订阅端点：只推订阅建立之后的新事件，不补历史。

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


# ── /remote/* 配置（令牌鉴权，完全开放，与桌面端一致）──

@remote_router.get("/config", dependencies=[Depends(require_token)])
def remote_get_config() -> dict[str, Any]:
    return settings_api.get_config()


@remote_router.put("/config", dependencies=[Depends(require_token)])
def remote_save_config(req: settings_api.SaveConfigReq) -> dict[str, Any]:
    return settings_api.save_config(req)


@remote_router.get("/providers", dependencies=[Depends(require_token)])
def remote_providers() -> dict[str, Any]:
    return providers_api.list_providers()


@remote_router.put("/providers/active", dependencies=[Depends(require_token)])
def remote_switch_provider(req: providers_api.ActiveModel) -> dict[str, Any]:
    return providers_api.switch_active(req)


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
