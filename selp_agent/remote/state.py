"""远程访问的启动状态：决定后端监听地址。

"启用远程访问"开关打开时监听 0.0.0.0（Tailscale / 局域网可达），
关闭时只监听 127.0.0.1。状态写在一个独立小文件里，供 main() 在
FastAPI lifespan 初始化之前读取；设置在下次启动应用时生效，不做热重启。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import USER_DATA_DIR

_STATE_FILE = USER_DATA_DIR / "remote-listen.json"
# 进程实际监听状态：main() 绑定前写入，供设置页判断「是否已生效」。
_RUNTIME_FILE = USER_DATA_DIR / "remote-runtime.json"


def set_listen_all(enabled: bool) -> None:
    """写入监听状态。由 remote/auth 的开关与访问码变更统一调用。

    状态文件写失败不影响访问码本身的操作，仅使本次设置在下次启动时可能不生效。
    """
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(
            json.dumps({"listen_all": bool(enabled)}), encoding="utf-8"
        )
    except OSError:
        pass


def get_bind_host(env_host: str | None = None) -> str:
    """返回 main() 应绑定的 host。

    优先级：显式环境变量 > 状态文件 > 默认回环。
    """
    if env_host:
        return env_host
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        if bool(data.get("listen_all")):
            return "0.0.0.0"
    except (OSError, ValueError, TypeError):
        pass
    return "127.0.0.1"


def record_runtime_listen(host: str, port: int) -> None:
    """记录本进程实际绑定的监听地址与端口（main() 调用，早于 uvicorn.run）。"""
    try:
        _RUNTIME_FILE.parent.mkdir(parents=True, exist_ok=True)
        _RUNTIME_FILE.write_text(
            json.dumps({"bind_host": host, "port": int(port), "pid": __import__("os").getpid()}),
            encoding="utf-8",
        )
    except OSError:
        pass


def get_runtime_listen() -> dict[str, Any]:
    """读取本进程记录的实际监听状态；无记录时返回空字典。"""
    try:
        data = json.loads(_RUNTIME_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def is_listening_all() -> bool:
    """当前进程是否实际监听所有网卡（0.0.0.0）。"""
    host = str(get_runtime_listen().get("bind_host", "")).strip()
    return host in ("0.0.0.0", "::", "*")
