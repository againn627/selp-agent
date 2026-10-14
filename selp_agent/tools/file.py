"""file: 文件读写工具"""

import os
import sys
from pathlib import Path

from .base import ToolDef, ToolRegistry, ToolResult
from ..config import resolve_project_path
from ..llm.vision import IMAGE_EXTENSIONS, IMAGE_RESULT_PREFIX, MAX_IMAGE_BYTES, image_data_url
from ..memory.file_memory import RULES_PATH


_APP_ROOT: Path | None = None


def _get_app_root() -> Path:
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
        # 开发模式：file.py -> tools/ -> selp_agent/ -> 项目根
        _APP_ROOT = Path(__file__).parent.parent.parent.resolve()
    return _APP_ROOT


def _is_restricted_path(p: Path) -> bool:
    """检查路径是否在 selp-agent 项目/安装目录内（禁止访问）。"""
    try:
        p.resolve().relative_to(_get_app_root())
        return True
    except ValueError:
        return False


def _is_memory_rules_path(p: Path) -> bool:
    """检查路径是否为记忆维护规范文件（只读）。"""
    return p.resolve() == RULES_PATH.resolve()


def _read_file(path: str, lines: int | None = None, offset: int = 1, context=None) -> str:
    requested = Path(path).expanduser().resolve()
    if _is_memory_rules_path(requested):
        p = requested
    else:
        try:
            p = resolve_project_path(path, (context or {}).get("project"))
        except ValueError as exc:
            return str(exc)
    if _is_restricted_path(p):
        return f"不允许访问 selp-agent 项目目录: {p}"
    if not p.exists():
        return f"文件不存在: {p}"
    if p.is_dir():
        return f"路径是目录: {p}"
    try:
        with open(p, encoding="utf-8") as f:
            all_lines = f.readlines()
            start = max(0, offset - 1)
            end = start + lines if lines else len(all_lines)
            return "".join(all_lines[start:end])
    except UnicodeDecodeError:
        return f"无法以文本方式读取: {p}"
    except Exception as e:
        return f"读取失败: {e}"


def _read_image(path: str, context=None) -> str | ToolResult:
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return str(exc)
    if _is_restricted_path(p):
        return f"不允许访问 selp-agent 项目目录: {p}"
    if not p.is_file():
        return f"图片文件不存在: {p}"
    if p.suffix.lower() not in IMAGE_EXTENSIONS:
        return f"不支持的图片格式: {p.suffix}"
    try:
        if p.stat().st_size > MAX_IMAGE_BYTES:
            return f"图片超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB 限制: {p}"
    except OSError as exc:
        return f"读取图片失败: {exc}"
    image_url = image_data_url(str(p))
    if image_url is None:
        return f"读取图片失败: {p}"
    return ToolResult(f"{IMAGE_RESULT_PREFIX}{p}", image_url=image_url)


def _write_text(path: Path, content: str, recorder) -> None:
    before = recorder.capture_before(path) if recorder is not None else None
    try:
        with open(path, "w", encoding="utf-8") as file:
            file.write(content)
    finally:
        if recorder is not None:
            recorder.capture_after(path, before)


def _write_file(path: str, content: str, context=None) -> str:
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return str(exc)
    if _is_restricted_path(p):
        return f"不允许访问 selp-agent 项目目录: {p}"
    if _is_memory_rules_path(p):
        return f"不允许修改记忆维护规范文件: {p}"
    recorder = (context or {}).get("change_recorder")
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        _write_text(p, content, recorder)
        return f"已写入: {p} ({len(content)} 字符)"
    except Exception as e:
        return f"写入失败: {e}"


def _edit_file(path: str, old_string: str, new_string: str, replace_all: bool = False, context=None) -> str:
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return str(exc)
    if _is_restricted_path(p):
        return f"不允许访问 selp-agent 项目目录: {p}"
    if _is_memory_rules_path(p):
        return f"不允许修改记忆维护规范文件: {p}"
    recorder = (context or {}).get("change_recorder")

    # 文件不存在时，空 old_string 表示创建新文件
    if not p.exists():
        if old_string == "":
            p.parent.mkdir(parents=True, exist_ok=True)
            try:
                _write_text(p, new_string, recorder)
                return f"已创建: {p} ({len(new_string)} 字符)"
            except Exception as e:
                return f"创建文件失败: {e}"
        return f"文件不存在: {p}"

    if p.is_dir():
        return f"路径是目录: {p}"

    try:
        with open(p, encoding="utf-8") as f:
            content = f.read()
    except UnicodeDecodeError:
        return f"无法以文本方式读取: {p}"
    except Exception as e:
        return f"读取失败: {e}"

    # 空 old_string 仅在文件为空时允许（等同于初始化内容）
    if old_string == "":
        if content != "":
            return " old_string 为空时只能用于创建新文件或覆盖空文件"
        try:
            _write_text(p, new_string, recorder)
            return f"已写入: {p} ({len(new_string)} 字符)"
        except Exception as e:
            return f"写入失败: {e}"

    if old_string == new_string:
        return "old_string 和 new_string 相同，无需修改"

    if old_string not in content:
        return f"未找到要替换的文本:\n{old_string}"

    matches = content.count(old_string)
    if matches > 1 and not replace_all:
        return (
            f"找到 {matches} 处匹配，但 replace_all 为 false。"
            f"请提供更多上下文使 old_string 唯一，或设置 replace_all 为 true 以全部替换。"
        )

    updated = content.replace(old_string, new_string) if replace_all else content.replace(old_string, new_string, 1)

    try:
        _write_text(p, updated, recorder)
        return f"已更新: {p}（替换 {'全部' if replace_all else '1'} 处，共 {len(updated)} 字符）"
    except Exception as e:
        return f"写入失败: {e}"


def _list_files(path: str = ".", context=None) -> str:
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return str(exc)
    if _is_restricted_path(p):
        return f"不允许访问 selp-agent 项目目录: {p}"
    if not p.is_dir():
        return f"不是目录: {p}"
    items = sorted(os.listdir(p))
    lines = []
    for name in items[:50]:
        fp = p / name
        tag = "/" if fp.is_dir() else ""
        lines.append(f"  {name}{tag}")
    return f"{p}/:\n" + "\n".join(lines)


def register_file_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(
        name="read_file",
        description="读取文件的部分内容。",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "lines": {"type": "integer", "description": "读取多少行"},
                "offset": {"type": "integer", "description": "从第几行开始读（从 1 开始）", "default": 1},
            },
            "required": ["path"],
        },
        handler=_read_file,
    ))
    registry.register(ToolDef(
        name="read_image",
        description="读取本地图片并把图片内容交给模型查看。支持 PNG、JPEG、WebP、GIF，最大 20 MB。",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "description": "图片路径"}},
            "required": ["path"],
        },
        handler=_read_image,
    ))
    registry.register(ToolDef(
        name="write_file",
        description="写入或覆盖文件。",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "content": {"type": "string", "description": "文件内容"},
            },
            "required": ["path", "content"],
        },
        handler=_write_file,
    ))
    registry.register(ToolDef(
        name="edit_file",
        description="编辑文件：通过 old_string 定位并替换为 new_string。",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "old_string": {"type": "string", "description": "要替换的文本（尽量提供唯一上下文）"},
                "new_string": {"type": "string", "description": "替换后的新文本"},
                "replace_all": {"type": "boolean", "description": "是否替换所有匹配项（默认 false）", "default": False},
            },
            "required": ["path", "old_string", "new_string"],
        },
        handler=_edit_file,
    ))
    registry.register(ToolDef(
        name="list_files",
        description="列出目录内容",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目录路径"},
            },
            "required": [],
        },
        handler=_list_files,
    ))
