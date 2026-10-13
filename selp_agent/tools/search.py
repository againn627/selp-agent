"""search: 基于 ripgrep 的快速文件查找工具"""

import subprocess
import sys
from pathlib import Path

from .base import ToolDef, ToolRegistry
from ..config import resolve_project_path

# ripgrep 二进制路径（项目自带，无需用户安装）
_VENDOR_DIR = Path(__file__).parent.parent / "vendor"
_RG_PATH = _VENDOR_DIR / "rg.exe"
_SUBPROCESS_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# selp-agent 自身代码目录（禁止搜索）
_APP_ROOT = None


def _get_app_root() -> Path:
    global _APP_ROOT
    if _APP_ROOT is not None:
        return _APP_ROOT
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).parent.resolve()
        selp_agent_dir = exe_dir / "selp_agent"
        _APP_ROOT = selp_agent_dir if selp_agent_dir.is_dir() else exe_dir
    else:
        _APP_ROOT = Path(__file__).parent.parent.parent.resolve()
    return _APP_ROOT


def _is_restricted_path(p: Path) -> bool:
    try:
        p.resolve().relative_to(_get_app_root())
        return True
    except ValueError:
        return False


def _rg_bin() -> str:
    """返回 rg 可执行文件路径，优先使用项目 vendor 目录下的，找不到则回退到系统 PATH 中的 rg。"""
    if _RG_PATH.exists():
        return str(_RG_PATH)
    # 回退：用户 PATH 中有 rg
    return "rg"


def _glob_files(pattern: str, path: str = ".", context=None) -> str:
    """通过 ripgrep --files + --glob 快速查找文件。"""
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return str(exc)
    if _is_restricted_path(p):
        return f"不允许搜索 selp-agent 项目目录: {p}"
    if not p.is_dir():
        return f"不是目录: {p}"

    try:
        result = subprocess.run(
            [_rg_bin(), "--files", "--glob", pattern, "--sort", "modified", str(p)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
    except FileNotFoundError:
        return "ripgrep (rg) 未找到，请确保 rg.exe 在 vendor/ 目录或系统 PATH 中"
    except subprocess.TimeoutExpired:
        return "搜索超时（60秒）"

    stdout = result.stdout or ""
    stderr = result.stderr or ""

    if result.returncode != 0 and stderr:
        return f"搜索失败: {stderr.strip()}"

    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        return f"未找到匹配的文件: {pattern}"

    shown = lines[:300]
    remainder = f"\n仅显示前 300 个文件；请缩小路径或搜索模式。" if len(lines) > 300 else ""
    return f"找到 {len(lines)} 个文件（模式: {pattern}）:\n" + "\n".join(shown) + remainder


def _grep_files(
    pattern: str,
    path: str = ".",
    file_type: str | None = None,
    output_mode: str = "files_with_matches",
    ignore_case: bool = False,
    context_lines: int = 0,
    head_limit: int = 50,
    context=None,
) -> str:
    """通过 ripgrep 按文件内容搜索。"""
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return str(exc)
    if _is_restricted_path(p):
        return f"不允许搜索 selp-agent 项目目录: {p}"
    if not p.exists():
        return f"路径不存在: {p}"

    args = [_rg_bin()]

    # 输出模式
    if output_mode == "content":
        pass  # rg 默认输出匹配行内容
    elif output_mode == "count":
        args.append("--count")
    else:
        args.append("--files-with-matches")

    # 大小写不敏感
    if ignore_case:
        args.append("-i")

    # 上下文行数
    if context_lines > 0:
        args.extend(["-C", str(context_lines)])

    # 按文件类型过滤
    if file_type:
        args.extend(["--type", file_type])

    # 限制结果数量
    if head_limit > 0:
        args.extend(["-m", str(head_limit)])

    args.extend([pattern, str(p)])

    try:
        result = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
    except FileNotFoundError:
        return "ripgrep (rg) 未找到，请确保 rg.exe 在 vendor/ 目录或系统 PATH 中"
    except subprocess.TimeoutExpired:
        return "搜索超时（60秒）"

    stdout = result.stdout or ""
    stderr = result.stderr or ""

    if result.returncode == 1:
        # rg returncode 1 = 没有匹配
        return f"未找到匹配内容: {pattern}"
    if result.returncode != 0 and stderr:
        return f"搜索失败: {stderr.strip()}"

    if not stdout:
        return f"未找到匹配内容: {pattern}"

    return stdout


def register_search_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(
        name="glob_files",
        description="按文件名模式快速查找文件，支持 glob 通配符（**/*.py, src/**/*.ts, *.json 等）。"
                    "基于 ripgrep 实现，比逐层 list_files 遍历快得多。",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Glob 匹配模式，如 **/*.py, src/**/*.ts, *.json, tests/**/test_*.py",
                },
                "path": {
                    "type": "string",
                    "description": "搜索的根目录，默认为当前目录",
                    "default": ".",
                },
            },
            "required": ["pattern"],
        },
        handler=_glob_files,
    ))

    registry.register(ToolDef(
        name="grep_files",
        description="按文件内容搜索，支持正则表达式。"
                    "基于 ripgrep 实现，可指定文件类型、大小写、上下文行等。",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "搜索的正则表达式模式",
                },
                "path": {
                    "type": "string",
                    "description": "搜索的根目录或文件，默认为当前目录",
                    "default": ".",
                },
                "file_type": {
                    "type": "string",
                    "description": "文件类型过滤，如 py, js, ts, rs, go, java, md, json, yaml, toml 等",
                },
                "output_mode": {
                    "type": "string",
                    "enum": ["files_with_matches", "content", "count"],
                    "description": "输出模式：files_with_matches 仅列出文件名（默认），content 显示匹配行及内容，count 显示每个文件的匹配次数",
                    "default": "files_with_matches",
                },
                "ignore_case": {
                    "type": "boolean",
                    "description": "是否忽略大小写",
                    "default": False,
                },
                "context_lines": {
                    "type": "integer",
                    "description": "匹配行上下文的行数（仅在 content 模式下有效）",
                    "default": 0,
                },
                "head_limit": {
                    "type": "integer",
                    "description": "限制匹配结果数量，默认 50，设为 0 不限制",
                    "default": 50,
                },
            },
            "required": ["pattern"],
        },
        handler=_grep_files,
    ))
