"""远程访问鉴权：访问码管理 + 无状态短期令牌。

访问码存在 module_config(remote, access_secret)，key 以 secret 结尾会自动 DPAPI 加密。
令牌用 HMAC 签名的无状态格式（base64(payload).base64(sig)），不引入额外依赖：
- 含版本号 ver，更换访问码即 ver+1，旧令牌全部失效；
- 含过期时间 exp（默认 24h；TTL 设为 0 表示永不过期，exp 记为 0）；
- 签名密钥由访问码派生，访问码一变密钥也变。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import string
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException

from .._backend_ref import get_backend
from . import state as listen_state

MODULE = "remote"
KEY_SECRET = "access_secret"
KEY_ENABLED = "enabled"
KEY_VER = "token_version"
KEY_TTL = "token_ttl_hours"
KEY_PUBLIC_URL = "public_base_url"
KEY_TUNNEL_URL = "tunnel_base_url"
KEY_REMOTE_MODE = "remote_mode"  # direct / tunnel：当前启用的连接方式，持久化供重启恢复
ENV_PUBLIC_URL = "SELPA_PUBLIC_URL"
DEFAULT_TTL_HOURS = 24

_CODE_ALPHABET = string.ascii_uppercase + string.digits  # 去掉易混淆的 I/O/0/1
_CODE_LENGTH = 12
_FAILED_ATTEMPTS: dict[str, tuple[int, float]] = {}  # ip -> (失败次数, 首次失败时间)
_MAX_ATTEMPTS = 8
_LOCK_SECONDS = 300


def _config():
    return get_backend().module_config


def get_config() -> dict[str, Any]:
    """读取远程访问配置（不返回访问码明文）。"""
    values = _config().get_module(MODULE, {
        KEY_ENABLED: False,
        KEY_VER: 1,
        KEY_TTL: DEFAULT_TTL_HOURS,
    })
    return {
        "enabled": bool(values.get(KEY_ENABLED, False)),
        "has_access_code": bool(values.get(KEY_SECRET)),
        "token_ttl_hours": int(values.get(KEY_TTL, DEFAULT_TTL_HOURS)),
        "version": int(values.get(KEY_VER, 1)),
        "public_base_url": get_public_url(),
        "tunnel_base_url": get_tunnel_url(),
        "direct_url": get_direct_url(),
        "remote_mode": get_remote_mode(),
    }


def get_public_url() -> str:
    """读取公网 HTTPS 基地址：优先设置页配置，其次环境变量默认，都没有则空。

    项目不绑定任何穿透工具，也不写死域名；谁部署谁配置自己的公网地址。
    """
    configured = str(_config().get_module(MODULE).get(KEY_PUBLIC_URL) or "").strip()
    if configured:
        return configured.rstrip("/")
    return os.environ.get(ENV_PUBLIC_URL, "").strip().rstrip("/")


def _normalize_public_url(url: str) -> str:
    """校验并规范化公网 HTTPS 地址；留空返回空串。"""
    url = (url or "").strip().rstrip("/")
    if url:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise HTTPException(400, "公网地址必须是完整的 https:// 地址（如 https://xxx.natfrp.cc）")
        if parsed.path not in ("", "/"):
            raise HTTPException(400, "公网地址只需域名部分，不要带路径")
    return url


def set_public_url(url: str) -> None:
    """设置当前生效的公网 HTTPS 地址；留空清除配置（回退到环境变量默认）。"""
    _config().set_module(MODULE, {KEY_PUBLIC_URL: _normalize_public_url(url) or None})


def get_tunnel_url() -> str:
    """读取第三方隧道的公网地址。独立存储，直连启动时不会覆盖它。"""
    return str(_config().get_module(MODULE).get(KEY_TUNNEL_URL) or "").strip().rstrip("/")


def get_direct_url() -> str:
    """读取一键直连的公网地址：由 Caddy 配置的域名拼出，独立于隧道地址。

    直连地址以前存在 public_base_url，会被隧道启动覆盖；改由 caddy_config.domain
    推导后，域名一经保存就稳定不变，两种连接方式可长期共存。
    """
    from . import caddy_manager

    cfg = caddy_manager.get_config()
    domain = cfg.get("domain") or ""
    if not domain:
        return ""
    port = int(cfg.get("port") or 443)
    suffix = "" if port == 443 else f":{port}"
    return f"https://{domain}{suffix}"


def set_tunnel_url(url: str) -> None:
    """设置第三方隧道的公网地址：只保存配置，真正生效需启动隧道时写入 public_base_url。"""
    _config().set_module(MODULE, {KEY_TUNNEL_URL: _normalize_public_url(url) or None})


def get_remote_mode() -> str:
    """读取当前启用的连接方式：direct / tunnel，未设置返回空串。"""
    return str(_config().get_module(MODULE).get(KEY_REMOTE_MODE) or "")


def set_remote_mode(mode: str) -> None:
    """记录当前启用的连接方式；仅接受 direct / tunnel。"""
    if mode not in ("direct", "tunnel"):
        raise HTTPException(400, "连接方式只能是 direct 或 tunnel")
    _config().set_module(MODULE, {KEY_REMOTE_MODE: mode})


def clear_remote_mode() -> None:
    """关闭远程访问时清除生效模式。"""
    _config().set_module(MODULE, {KEY_REMOTE_MODE: None})


def generate_code() -> str:
    """生成新访问码，同时令牌版本 +1（使旧令牌失效），返回明文一次。"""
    code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
    current = get_config()
    _config().set_module(MODULE, {
        KEY_SECRET: code,
        KEY_ENABLED: True,
        KEY_VER: current["version"] + 1,
    })
    listen_state.set_listen_all(True)
    return code


def set_code(code: str) -> None:
    """手动设置访问码，令牌版本 +1。"""
    code = (code or "").strip().upper()
    if len(code) < 6:
        raise HTTPException(400, "访问码至少 6 位")
    current = get_config()
    _config().set_module(MODULE, {
        KEY_SECRET: code,
        KEY_ENABLED: True,
        KEY_VER: current["version"] + 1,
    })
    listen_state.set_listen_all(True)


def get_code() -> str:
    """读取当前访问码明文。仅供本机管理接口生成配对二维码使用。"""
    return str(_config().get_module(MODULE).get(KEY_SECRET) or "")


def clear_code() -> None:
    """吊销访问码，关闭远程访问，令牌版本 +1。"""
    current = get_config()
    _config().set_module(MODULE, {
        KEY_SECRET: None,
        KEY_ENABLED: False,
        KEY_VER: current["version"] + 1,
    })
    listen_state.set_listen_all(False)


def set_enabled(enabled: bool) -> None:
    """开关远程访问（不影响访问码本身）。监听地址在重启应用后生效。"""
    _config().set_module(MODULE, {KEY_ENABLED: bool(enabled)})
    listen_state.set_listen_all(bool(enabled))


def set_ttl(hours: int) -> None:
    # 0 表示永不过期：令牌不过期，但仍可随时通过更换访问码整体踢下线。
    if hours < 0 or hours > 720:
        raise HTTPException(400, "令牌有效期需在 0–720 小时之间（0 表示永不过期）")
    _config().set_module(MODULE, {KEY_TTL: int(hours)})


def _signing_key() -> bytes:
    """签名密钥 = 访问码 + 版本号，访问码或版本变化都会使旧令牌失效。"""
    values = _config().get_module(MODULE)
    secret = str(values.get(KEY_SECRET) or "")
    version = int(values.get(KEY_VER, 1))
    if not secret:
        raise HTTPException(503, "远程访问未配置访问码")
    return hashlib.sha256(f"{secret}|{version}|selp-remote".encode("utf-8")).digest()


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_token() -> tuple[str, float]:
    """签发令牌，返回 (token, expires_at)。expires_at=0 表示永不过期。"""
    values = _config().get_module(MODULE, {KEY_TTL: DEFAULT_TTL_HOURS})
    version = int(values.get(KEY_VER, 1))
    ttl = int(values.get(KEY_TTL, DEFAULT_TTL_HOURS))
    expires_at = time.time() + ttl * 3600 if ttl > 0 else 0
    payload = {"ver": version, "exp": expires_at}
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64encode(hmac.new(_signing_key(), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}", expires_at


def verify_token(token: str) -> bool:
    """校验令牌签名、版本与有效期。"""
    if not token or "." not in token:
        return False
    body, _, sig = token.partition(".")
    expected = _b64encode(hmac.new(_signing_key(), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        payload = json.loads(_b64decode(body))
    except (ValueError, TypeError):
        return False
    values = _config().get_module(MODULE)
    if int(payload.get("ver", -1)) != int(values.get(KEY_VER, 1)):
        return False
    exp = float(payload.get("exp", 0))
    # exp<=0 表示永不过期；否则必须在有效期内。
    return exp <= 0 or exp > time.time()


def login(access_code: str, client_ip: str) -> tuple[str, float]:
    """校验访问码并签发令牌；含简单失败限流。"""
    now = time.time()
    attempts, first_at = _FAILED_ATTEMPTS.get(client_ip, (0, now))
    if attempts >= _MAX_ATTEMPTS and now - first_at < _LOCK_SECONDS:
        raise HTTPException(429, "尝试次数过多，请稍后再试")

    values = _config().get_module(MODULE)
    if not values.get(KEY_ENABLED):
        raise HTTPException(403, "远程访问未启用")
    secret = str(values.get(KEY_SECRET) or "")
    if not secret or not hmac.compare_digest((access_code or "").strip().upper(), secret):
        if attempts == 0 or now - first_at >= _LOCK_SECONDS:
            _FAILED_ATTEMPTS[client_ip] = (1, now)
        else:
            _FAILED_ATTEMPTS[client_ip] = (attempts + 1, first_at)
        raise HTTPException(401, "访问码错误")
    _FAILED_ATTEMPTS.pop(client_ip, None)
    return issue_token()


def token_from_header(authorization: str) -> str:
    prefix = "Bearer "
    if authorization.startswith(prefix):
        return authorization[len(prefix):].strip()
    return ""
