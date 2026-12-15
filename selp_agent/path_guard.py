"""selp-agent 自身程序目录的访问边界。

自身程序目录允许读取（模型需要查阅自己的实现、配置和资源），只禁止写入，
避免 AI 改坏正在运行的程序本体。file / search / change_tracking 共用同一份判断，
不在各处各写一份。
"""

from __future__ import annotations

import sys
from pathlib import Path

from .config import SKILLS_DIR, USER_DATA_DIR

_APP_ROOT: Path | None = None


def app_root() -> Path:
    """获取 selp-agent 项目/安装根目录（自身程序目录）。"""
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


def is_self_path(p: Path) -> bool:
    """检查路径是否在 selp-agent 项目/安装目录内。"""
    try:
        p.resolve().relative_to(app_root())
        return True
    except ValueError:
        return False


def _is_skill_path(p: Path) -> bool:
    """检查路径是否在 skill 目录内（用户数据，允许文件工具直接读写）。"""
    try:
        return p.resolve().is_relative_to(SKILLS_DIR)
    except (OSError, ValueError):
        return False


def write_blocked(p: Path) -> bool:
    """检查路径是否禁止写入（自身程序目录只读，skill 目录例外）。"""
    target = p.resolve()
    if target.is_relative_to(USER_DATA_DIR / "contexts") or target.is_relative_to(USER_DATA_DIR / "context-objects"):
        return True
    return is_self_path(target) and not _is_skill_path(target)
