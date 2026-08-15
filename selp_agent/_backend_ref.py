"""全局 BackendApp 引用的单点注册模块。

独立成单独模块以打破 server ↔ api 路由的循环导入：
- server.py 在 lifespan 启动时通过 `set_backend(b)` 写入
- api/* 路由通过 `get_backend()` 读取
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .server import BackendApp

_backend: "BackendApp | None" = None


def set_backend(b: "BackendApp | None") -> None:
    global _backend
    _backend = b


def get_backend() -> "BackendApp":
    from fastapi import HTTPException
    if _backend is None:
        raise HTTPException(503, "后端未就绪")
    return _backend
