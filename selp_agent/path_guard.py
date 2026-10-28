"""selp-agent 自身代码目录的访问边界。

file / search / change_tracking 共用同一份判断，避免“禁止访问自身目录”的规则
在多处各写一份后发生漂移。
"""

from __future__ import annotations

import sys
from pathlib import Path

_APP_ROOT: Path | None = None


def app_root() -> Path:
    """获取 selp-agent 项目/安装根目录（禁止 AI 访问自身代码）。"""
    global _APP_ROOT
    if _APP_ROOT is not None:
        return _APP_ROOT
    if getattr(sys, "frozen", False):
        # 打包模式：优先限制 exe 同目录下的 selp_agent/ 子目录，没有则限制整个安装目录
        exe_dir = Path(sys.executable).parent.resolve()
        selp_agent_dir = exe_dir / "selp_agent"
        _APP_ROOT = selp_agent_dir if selp_agent_dir.is_dir() else exe_dir
    else:
        # 开发模式：本文件位于 selp_agent/，上一级即项目根
        _APP_ROOT = Path(__file__).parent.parent.resolve()
    return _APP_ROOT


def is_restricted_path(p: Path) -> bool:
    """检查路径是否在 selp-agent 项目/安装目录内（禁止访问）。"""
    try:
        p.resolve().relative_to(app_root())
        return True
    except ValueError:
        return False
