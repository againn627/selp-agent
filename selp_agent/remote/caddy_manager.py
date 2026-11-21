"""内置 Caddy 管理：用 DNS challenge 签证书，反代到本机后端端口。

证书通过阿里云 DNS challenge 签发，不需要公网 80/443 入站做验证（绕开家宽端口封锁）。
AccessKey 通过进程环境变量注入、Caddyfile 用 {$VAR} 占位，不写进配置文件明文。
IPv6 直连的流量最终仍需路由器 IPv6 防火墙放行监听端口（默认 443）到本机。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from ..config import USER_DATA_DIR
from ..logging_utils import get_logger
from ..process_utils import popen_group_options, terminate_process_tree

MODULE = "remote"
KEY_CADDY = "caddy_config"  # domain, port（凭证复用 ddns_config 里的 access_key）
CADDY_DATA = USER_DATA_DIR / "caddy"
CADDYFILE = CADDY_DATA / "Caddyfile"
PID_FILE = CADDY_DATA / "caddy.pid"
log = get_logger("selp_agent.remote.caddy")


def _config():
    from .._backend_ref import get_backend
    return get_backend().module_config


def caddy_binary() -> Path:
    """定位内置 caddy.exe。

    - 开发态：源码 selp_agent/vendor/caddy.exe。
    - 打包态：与 rg.exe 一致，PyInstaller onedir 会把 binaries 放进 _internal；
      兼容两种布局（有/无 _internal），优先 _MEIPASS。
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).parent
        meipass = Path(getattr(sys, "_MEIPASS", str(exe_dir)))
        roots = [meipass, exe_dir, exe_dir / "_internal"]
        candidates = [root / "selp_agent" / "vendor" / "caddy.exe" for root in roots]
    else:
        candidates = [Path(__file__).resolve().parent.parent / "vendor" / "caddy.exe"]
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]  # 返回期望路径，由调用方判断存在性并给出提示


def get_config() -> dict[str, Any]:
    raw = _config().get_module(MODULE).get(KEY_CADDY) or {}
    return {
        "domain": str(raw.get("domain") or ""),
        "port": int(raw.get("port") or 443),
    }


def set_config(domain: str, port: int) -> None:
    domain = domain.strip().lower().rstrip("/")
    if domain.startswith("https://"):
        domain = domain[8:]
    if domain.startswith("http://"):
        domain = domain[7:]
    domain = domain.split(":")[0].rstrip("/")
    if not domain or "." not in domain:
        raise ValueError("域名格式不正确（如 home.example.com）")
    if not (1 <= int(port) <= 65535):
        raise ValueError("端口需在 1–65535 之间")
    _config().set_module(MODULE, {KEY_CADDY: {"domain": domain, "port": int(port)}})


def _render_caddyfile(domain: str, listen_port: int, backend_port: int) -> str:
    # 监听端口非 443 时，Caddy 不会自动 HTTPS，需显式写 https://域名:端口
    addr = domain if listen_port == 443 else f"{domain}:{listen_port}"
    storage_dir = (CADDY_DATA / "storage").as_posix()
    # 用 tab 缩进（caddy fmt 标准），避免启动时产生格式警告
    return f"""# 由 selp-agent 自动生成，请勿手动修改
{{
	auto_https disable_redirects
	storage file_system "{storage_dir}"
}}

https://{addr} {{
	tls {{
		dns alidns {{
			access_key_id {{env.SELP_ALIDNS_AK}}
			access_key_secret {{env.SELP_ALIDNS_SK}}
		}}
	}}
	reverse_proxy 127.0.0.1:{backend_port}
}}
"""


def _read_pid() -> int | None:
    try:
        return int(PID_FILE.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).stdout
            return str(pid) in out and "caddy" in out.lower()
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def start(backend_port: int, access_key_id: str, access_key_secret: str) -> dict[str, Any]:
    """生成配置并启动 Caddy；已在运行则先停止。"""
    cfg = get_config()
    if not cfg["domain"]:
        raise RuntimeError("请先配置直连域名")
    if not access_key_id or not access_key_secret:
        raise RuntimeError("缺少阿里云 AccessKey，请先完成 DDNS 配置")

    binary = caddy_binary()
    if not binary.is_file():
        raise RuntimeError(f"未找到内置 Caddy 程序：{binary}（请确认安装包完整）")

    stop()
    CADDY_DATA.mkdir(parents=True, exist_ok=True)
    CADDYFILE.write_text(_render_caddyfile(cfg["domain"], cfg["port"], backend_port), encoding="utf-8")

    env = os.environ.copy()
    env["SELP_ALIDNS_AK"] = access_key_id
    env["SELP_ALIDNS_SK"] = access_key_secret
    # 把 Caddy 的自动保存配置也约束在数据目录内，不污染用户 AppData
    env["XDG_CONFIG_HOME"] = str(CADDY_DATA / "config")
    log_file = CADDY_DATA / "caddy.log"
    try:
        handle = open(log_file, "ab")
        process = subprocess.Popen(
            [str(binary), "run", "--config", str(CADDYFILE), "--adapter", "caddyfile"],
            stdout=handle, stderr=subprocess.STDOUT, env=env,
            **popen_group_options(),
        )
    except Exception as exc:
        raise RuntimeError(f"启动 Caddy 失败：{exc}") from exc
    PID_FILE.write_text(str(process.pid), encoding="ascii")
    log.info("Caddy 已启动: pid=%s domain=%s port=%s", process.pid, cfg["domain"], cfg["port"])
    return status()


def auto_start_if_enabled(backend_port: int) -> dict[str, Any]:
    """应用启动时按持久化配置自动恢复直连服务。

    仅当远程访问总开关开启、生效模式为 direct、且域名与 AccessKey 齐全时拉起
    Caddy；任一条件不满足则静默跳过，不抛异常（不影响后端正常启动）。
    """
    from . import auth

    idle = {"attempted": False, "running": False, "reason": ""}
    try:
        cfg = auth.get_config()
        if not cfg.get("enabled") or cfg.get("remote_mode") != "direct":
            return idle
        caddy_cfg = get_config()
        if not caddy_cfg["domain"]:
            return {**idle, "reason": "未配置直连域名"}
        raw = _config().get_module(MODULE).get("ddns_config") or {}
        ak_id = str(raw.get("access_key_id") or "")
        ak_secret = str(raw.get("access_key_secret") or "")
        if not ak_id or not ak_secret:
            return {**idle, "reason": "缺少阿里云 AccessKey"}
        result = start(backend_port, ak_id, ak_secret)
        return {"attempted": True, "running": bool(result.get("running")), "reason": ""}
    except Exception as exc:
        log.warning("启动时自动拉起直连失败：%s", exc)
        return {"attempted": True, "running": False, "reason": str(exc) or exc.__class__.__name__}


def stop() -> dict[str, Any]:
    pid = _read_pid()
    if _pid_alive(pid):
        # 用 PID 直接 kill，避免跨进程拿不到 Popen 对象
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=8,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        log.info("Caddy 已停止: pid=%s", pid)
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    return status()


def status() -> dict[str, Any]:
    cfg = get_config()
    pid = _read_pid()
    running = _pid_alive(pid)
    domain = cfg["domain"]
    port = cfg["port"]
    address = ""
    if domain:
        address = f"https://{domain}" + ("" if port == 443 else f":{port}")
    log_path = CADDY_DATA / "caddy.log"
    try:
        # 设置页把日志做成可点击链接，需保证文件真实存在，否则点击无反应。
        CADDY_DATA.mkdir(parents=True, exist_ok=True)
        log_path.touch(exist_ok=True)
    except OSError:
        pass
    return {
        "configured": bool(domain),
        "running": running,
        "pid": pid if running else None,
        "address": address,
        "port": port,
        "log_path": str(log_path),
    }
