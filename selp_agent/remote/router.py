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
import re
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


def _tailscale_exe() -> str:
    """定位 tailscale 可执行文件；未安装返回空串。"""
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    return exe if exe and os.path.exists(exe) else ""


def _ts_run(exe: str, args: list[str], timeout: float = 3) -> tuple[str, str, int]:
    """调用 tailscale 子进程，返回 (stdout, stderr, returncode)。失败不抛异常。"""
    if not exe:
        return "", "tailscale 未安装", -1
    try:
        result = subprocess.run(
            [exe, *args], capture_output=True, text=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.stdout or "", result.stderr or "", int(result.returncode)
    except subprocess.TimeoutExpired:
        return "", "命令执行超时（可能是首次授权在等待网页确认）", -2
    except (OSError, subprocess.SubprocessError) as exc:
        return "", str(exc), -1


def _tailscale_status(exe: str) -> dict[str, Any]:
    """读 tailscale status --json，返回解析后的字典；失败返回空字典。"""
    raw, _, _ = _ts_run(exe, ["status", "--json"], timeout=3)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _tailscale_info(exe: str) -> tuple[str, str, str]:
    """一次 status 调用拿到 (IPv4, MagicDNS 域名, 本机 NodeID)。"""
    data = _tailscale_status(exe)
    self_info = data.get("Self") or {}
    dnsname = str(self_info.get("DNSName") or "").rstrip(".")
    ipv4 = ""
    for ip in self_info.get("TailscaleIPs") or []:
        if isinstance(ip, str) and ip.startswith("100."):
            ipv4 = ip
            break
    node_id = str(self_info.get("ID") or "")
    return ipv4, dnsname, node_id


def _authorize_url(node_id: str) -> str:
    """构造 Tailnet 开启 Serve 功能的一次性授权链接。"""
    if not node_id:
        return "https://login.tailscale.com/admin/settings/general"
    return f"https://login.tailscale.com/f/serve?node={node_id}"


def _collect_proxy_ports(node: Any) -> set[int]:
    """递归收集 serve 配置里所有 Proxy 目标的本地端口。"""
    ports: set[int] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "Proxy" and isinstance(value, str):
                match = re.search(r":(\d{2,5})(?=/|$)", value)
                if match:
                    ports.add(int(match.group(1)))
            else:
                ports |= _collect_proxy_ports(value)
    elif isinstance(node, list):
        for item in node:
            ports |= _collect_proxy_ports(item)
    return ports


def _serve_https_map(exe: str) -> dict[int, int]:
    """解析 serve 配置，返回 {本地代理端口: 对外 HTTPS 端口}。

    tailscale serve status --json 结构示例：
      {"HTTPS": {"443": {"/": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:6790"}}}}}}
    安装版挂 443→6790、测试版挂 8443→6791 时可同时存在。
    """
    raw, _, _ = _ts_run(exe, ["serve", "status", "--json"], timeout=3)
    raw = raw.strip()
    if not raw or raw in ("{}", "null"):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}

    result: dict[int, int] = {}

    # 新版：Web 的 key 是 host:port，port 即对外端口；其下 Handlers 里有 Proxy。
    web = data.get("Web") or {}
    if isinstance(web, dict):
        # TCP 中标了 HTTPS:true 的端口，用于 key 不带端口（默认 443）时兜底。
        tcp = data.get("TCP") or {}
        https_tcp_ports: list[int] = []
        if isinstance(tcp, dict):
            for port, meta in tcp.items():
                if isinstance(meta, dict) and meta.get("HTTPS"):
                    try:
                        https_tcp_ports.append(int(port))
                    except (ValueError, TypeError):
                        pass
        for hostport, routes in web.items():
            match = re.search(r":(\d{2,5})$", str(hostport))
            exposed = int(match.group(1)) if match else (
                https_tcp_ports[0] if len(https_tcp_ports) == 1 else None
            )
            if exposed is None:
                continue
            for local_port in _collect_proxy_ports(routes):
                result[local_port] = exposed

    # 旧版：HTTPS 的 key 直接是对外端口。
    if not result:
        for exposed, routes in (data.get("HTTPS") or {}).items():
            try:
                exposed_port = int(exposed)
            except (ValueError, TypeError):
                continue
            for local_port in _collect_proxy_ports(routes):
                result[local_port] = exposed_port
    return result


def _serve_commands(port: int) -> tuple[str, str]:
    """给出该端口开启/关闭 HTTPS 的推荐命令。

    安装版固定 6790 用默认对外 443；其它端口（开发版 6791）用 8443，
    这样两个版本可同时对外提供 HTTPS 而不冲突。
    """
    if port == 6790:
        return "tailscale serve --bg 6790", "tailscale serve --bg 6790 off"
    return (
        f"tailscale serve --https=8443 --bg {port}",
        f"tailscale serve --https=8443 --bg {port} off",
    )


def _access_state(port: int) -> dict[str, Any]:
    """集中计算访问地址与 HTTPS 状态，供 status / access-address 共用。"""
    exe = _tailscale_exe()
    ip, dnsname, node_id = _tailscale_info(exe)
    https_map = _serve_https_map(exe)
    exposed = https_map.get(port)
    https = exposed is not None and bool(dnsname)
    if https:
        suffix = "" if exposed == 443 else f":{exposed}"
        address = f"https://{dnsname}{suffix}"
    elif ip:
        address = f"http://{ip}:{port}"
    else:
        address = f"http://电脑的Tailscale地址:{port}"
    command, off_command = _serve_commands(port)
    return {
        "access_address": address,
        "tailscale_detected": bool(ip),
        "tailscale_running": bool(ip or dnsname),
        "https_enabled": https,
        "https_hostname": dnsname,
        "https_exposed_port": exposed,
        "serve_ports": sorted(https_map.keys()),
        "serve_command": command,
        "serve_off_command": off_command,
        "authorize_url": _authorize_url(node_id),
    }


def _apply_serve(port: int, enable: bool) -> dict[str, Any]:
    """开启/关闭本机端口的 Tailscale Serve；幂等。返回结果状态与错误信息。

    首次使用需在 tailnet 网页授权 Serve 功能，命令会卡住等待；用短超时捕获，
    并给出授权链接，让前端引导用户点一次。
    """
    exe = _tailscale_exe()
    if not exe:
        return {"ok": False, "error": "未找到 Tailscale，请先安装并登录"}
    ip, dnsname, node_id = _tailscale_info(exe)
    if not (ip or dnsname):
        return {"ok": False, "error": "Tailscale 未登录或未连接，请先在系统托盘确认已连接"}

    # 幂等：已配置就不再执行开启命令，已撤销就不再执行关闭命令。
    current_exposed = _serve_https_map(exe).get(port)
    if enable and current_exposed is not None:
        return {"ok": True, "exposed_port": current_exposed, "unchanged": True}
    if not enable and current_exposed is None:
        return {"ok": True, "unchanged": True}

    command, off_command = _serve_commands(port)
    # _serve_commands 生成的命令首词是 "tailscale"，但 _ts_run 已经带 exe 路径，
    # 所以去掉首词，只把子命令和参数传给 tailscale.exe。
    tokens = (command if enable else off_command).split()
    args = tokens[1:] if tokens and tokens[0] == "tailscale" else tokens
    _, stderr, code = _ts_run(exe, args, timeout=6)

    # 命令成功后再次读实际状态，以 serve 配置为准。
    exposed = _serve_https_map(exe).get(port) if enable else None
    if enable and exposed is not None:
        return {"ok": True, "exposed_port": exposed}
    if not enable and exposed is None:
        return {"ok": True}

    # 没生效：判断是不是首次授权问题。
    # 超时（code==-2）通常就是命令在等网页授权；stderr 也可能直接说 not enabled。
    combined = f"{stderr}".lower()
    needs_auth = (
        code == -2
        or "not enabled" in combined
        or ("serve" in combined and "enable" in combined)
    )
    error = stderr.strip() if stderr.strip() else f"命令执行未生效（退出码 {code}）"
    if needs_auth:
        error = "Tailscale Serve 尚未在网页授权（整个网络只需一次），请在下方打开授权页完成授权后重试。"
    result: dict[str, Any] = {
        "ok": False,
        "error": error,
        "needs_authorization": needs_auth,
        "authorize_url": _authorize_url(node_id),
    }
    return result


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
        # 新方案立即生效，不再需要重启；保留字段兼容旧前端类型。
        "needs_restart": False,
        "port": port,
        **access,
        # 开关已开但 HTTPS 没配上 → 前端提示重试或引导授权。
        "serve_pending": bool(config.get("enabled")) and not access["https_enabled"],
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
    """开关远程访问：直接配置/撤销 Tailscale Serve，立即生效，不重启。"""
    auth.set_enabled(req.enabled)
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    result = _apply_serve(port, req.enabled)
    return {**auth.get_config(), "port": port, **_access_state(port), "apply_result": result}


@admin_router.post("/serve/apply")
def admin_serve_apply(req: EnabledReq) -> dict[str, Any]:
    """手动重试配置/撤销 Serve（前端「重试」按钮用），不改启用开关本身。"""
    runtime = listen_state.get_runtime_listen()
    port = int(runtime.get("port") or os.environ.get("SELPA_BACKEND_PORT") or 6790)
    result = _apply_serve(port, req.enabled)
    return {"port": port, **_access_state(port), "apply_result": result}


@admin_router.put("/ttl")
def admin_set_ttl(req: TtlReq) -> dict[str, Any]:
    auth.set_ttl(req.hours)
    return auth.get_config()
