"""IPv6 DDNS 调度：定时把本机公网 IPv6 写进用户的阿里云域名。

- 公网 IPv6 从多个公开 echo 服务获取（都不通则说明本机没有 IPv6 出口）。
- 状态写 module_config(remote, ddns_state)，不落明文凭证。
- 后台守护线程按 TTL 刷新，地址没变不写 DNS（省 API 调用）。
"""
from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time
import urllib.request
from typing import Any

from ..logging_utils import get_logger
from . import aliyun_dns

MODULE = "remote"
KEY_DDNS = "ddns_config"        # domain, rr, access_key_id（非敏感）, access_key_secret（DPAPI 加密）
KEY_DDNS_STATE = "ddns_state"   # ipv6, action, error, updated_at
# 国内可达的 IPv6 DNS，仅用来让内核选出本机出口 IPv6（UDP connect 不需真正通信）
_PROBE_V6_TARGETS = ("2400:3200::1", "2402:4e00::", "2400:3200:baba::1")  # 阿里/腾讯 DNS
_ECHO_URLS = (
    "https://ipv6.icanhazip.com",
    "https://api64.ipify.org?format=json",
)
_DEFAULT_INTERVAL = 300  # 5 分钟
log = get_logger("selp_agent.remote.ddns")


def _config():
    from .._backend_ref import get_backend
    return get_backend().module_config


def get_config() -> dict[str, Any]:
    raw = _config().get_module(MODULE).get(KEY_DDNS) or {}
    return {
        "domain": str(raw.get("domain") or ""),
        "rr": str(raw.get("rr") or ""),
        "has_access_key": bool(raw.get("access_key_id")) and bool(raw.get("access_key_secret")),
        "access_key_id": str(raw.get("access_key_id") or ""),
    }


def set_config(domain: str, rr: str, access_key_id: str, access_key_secret: str) -> None:
    domain = domain.strip().lower().rstrip(".")
    rr = rr.strip().lower().rstrip(".")
    current = _config().get_module(MODULE).get(KEY_DDNS) or {}
    # Secret 不回传前端；留空表示沿用已保存的密钥（get_module 返回的是解密明文）
    access_key_id = access_key_id.strip() or str(current.get("access_key_id") or "")
    access_key_secret = access_key_secret.strip() or str(current.get("access_key_secret") or "")
    if not domain or "." not in domain:
        raise ValueError("域名格式不正确（如 example.com）")
    if not rr or rr == "*" or "." in rr:
        raise ValueError("主机记录格式不正确（如 home，不要带域名后缀）")
    if not access_key_id or not access_key_secret:
        raise ValueError("AccessKey ID 和 Secret 不能为空")
    _config().set_module(MODULE, {
        KEY_DDNS: {
            "domain": domain,
            "rr": rr,
            "access_key_id": access_key_id,
            "access_key_secret": access_key_secret,  # secret 后缀 → DPAPI 加密
        }
    })


def clear_config() -> None:
    _config().set_module(MODULE, {KEY_DDNS: None, KEY_DDNS_STATE: None})


def get_state() -> dict[str, Any]:
    state = _config().get_module(MODULE).get(KEY_DDNS_STATE) or {}
    return {
        "enabled": bool((_config().get_module(MODULE).get(KEY_DDNS) or {}).get("domain")),
        "ipv6": str(state.get("ipv6") or ""),
        "action": str(state.get("action") or ""),
        "error": str(state.get("error") or ""),
        "updated_at": float(state.get("updated_at") or 0),
    }


def _set_state(**values: Any) -> None:
    state = dict(_config().get_module(MODULE).get(KEY_DDNS_STATE) or {})
    state.update(values)
    _config().set_module(MODULE, {KEY_DDNS_STATE: state})


def detect_public_ipv6() -> str:
    """返回本机公网 IPv6（全局单播），没有则抛异常。

    首选 socket 法：向国内 IPv6 DNS 做 UDP connect，让内核选出本机出口 IPv6，
    getsockname 即当前实际用于 IPv6 通信的全局地址。不依赖境外 HTTP 服务，
    快且稳；失败再退回 HTTP echo 服务。
    """
    last_error = "无法检测公网 IPv6"
    for target in _PROBE_V6_TARGETS:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            sock.settimeout(3)
            sock.connect((target, 53))
            address = ipaddress.ip_address(sock.getsockname()[0])
            if address.version == 6 and address.is_global:
                return str(address)
            last_error = f"出口地址不是公网 IPv6: {address}"
        except Exception as exc:
            last_error = str(exc) or exc.__class__.__name__
        finally:
            if sock is not None:
                sock.close()
    for url in _ECHO_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "selp-agent-ddns/1"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                text = resp.read().decode("utf-8", "replace").strip()
            if text.startswith("{"):
                text = str(json.loads(text).get("ip") or "")
            address = ipaddress.ip_address(text)
            if address.version == 6 and address.is_global:
                return str(address)
            last_error = f"{url} 返回的不是公网 IPv6: {text[:40]}"
        except Exception as exc:
            last_error = str(exc) or exc.__class__.__name__
    raise RuntimeError(last_error)


def refresh_once() -> dict[str, Any]:
    """刷新一次：检测 IPv6 → 更新 DNS → 记状态。返回新状态。"""
    cfg = _config().get_module(MODULE).get(KEY_DDNS) or {}
    if not cfg.get("domain"):
        raise RuntimeError("尚未配置 DDNS")
    ipv6 = detect_public_ipv6()
    action = aliyun_dns.upsert_aaaa(
        str(cfg["domain"]), str(cfg["rr"]), ipv6,
        str(cfg.get("access_key_id") or ""), str(cfg.get("access_key_secret") or ""),
    )
    _set_state(ipv6=ipv6, action=action, error="", updated_at=time.time())
    log.info("DDNS 刷新成功: %s.%s -> %s (%s)", cfg["rr"], cfg["domain"], ipv6, action)
    return get_state()


def start_loop(interval: int = _DEFAULT_INTERVAL) -> None:
    """后台刷新守护线程：随进程退出，地址未变也只查不写。"""
    def loop() -> None:
        while True:
            try:
                if not (_config().get_module(MODULE).get(KEY_DDNS) or {}).get("domain"):
                    time.sleep(min(interval, 30))
                    continue
                refresh_once()
            except Exception as exc:
                _set_state(error=str(exc) or exc.__class__.__name__, updated_at=time.time())
                log.warning("DDNS 刷新失败: %s", exc)
            time.sleep(interval)

    threading.Thread(target=loop, name="selp-ddns", daemon=True).start()
