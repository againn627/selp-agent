"""file: 文件读写工具"""

import codecs
import json
import os
import re
import stat
import tempfile
from pathlib import Path
import hashlib

from .base import ToolDef, ToolRegistry, ToolResult
from .status import CODE_CANCELLED
from ..attachments import AttachmentError, fetch_image_url, store_image
from ..config import resolve_project_path
from ..memory.file_memory import INSTRUCTIONS_PATH, memory_documents_dir
from ..path_guard import write_blocked
from ..text_edit import compare_text, replace_text


_MAX_READ_CHARS = 20_000


def _is_user_instructions_path(p: Path) -> bool:
    """检查路径是否为用户指令文件（模型只读）。"""
    return p.resolve() == INSTRUCTIONS_PATH.resolve()


def _is_memory_document(p: Path, project=None) -> bool:
    """只对全局和当前项目的 Markdown 资料开放自身目录写入。"""
    if p.suffix.lower() != ".md":
        return False
    target = p.resolve()
    project_id = getattr(project, "project_id", "default")
    return any(target.is_relative_to(directory.absolute()) for directory in (
        memory_documents_dir("global"), memory_documents_dir("project", project_id),
    ))


def _read_file(path: str, lines: int = 200, offset: int = 1, column: int = 1, context=None) -> ToolResult:
    if not 1 <= lines <= 500 or offset < 1 or column < 1:
        return ToolResult.error("lines 必须在 1 到 500 之间，offset 和 column 必须 >= 1。", "INVALID_ARGUMENT")
    requested = Path(path).expanduser().resolve()
    if _is_user_instructions_path(requested):
        p = requested
    else:
        try:
            p = resolve_project_path(path, (context or {}).get("project"))
        except ValueError as exc:
            return ToolResult.error(str(exc))
    if not p.exists():
        return ToolResult.error(f"文件不存在: {p}")
    if p.is_dir():
        # 模型常用 read_file 试探目录；直接回目录清单，省一次 list_files 调用。
        names = sorted(os.listdir(p))[:50]
        listing = "\n".join(f"  {name}{'/' if (p / name).is_dir() else ''}" for name in names)
        return ToolResult(f"{p} 是目录，不是文件。以下为目录内容（最多 50 项）：\n{listing}\n改用 read_file 读取具体文件，或用 list_files/glob_files 浏览。")
    try:
        with open(p, "rb") as f:
            header = f.read(4)
            # UTF-32 LE 与 UTF-16 LE 共用 FF FE 前缀，必须先匹配较长的 BOM。
            if header.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
                encoding = "utf-32"
            elif header.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
                encoding = "utf-16"
            else:
                encoding = "utf-8-sig"
            f.seek(0)
            all_lines = f.read().decode(encoding).splitlines()
        total = len(all_lines)
        if offset <= total and column > len(all_lines[offset - 1]) + 1:
            return ToolResult.error("column 超过该行末尾；请使用上次返回的 next_column。", "INVALID_ARGUMENT")
        content: list[str] = []
        remaining = _MAX_READ_CHARS
        next_offset = min(offset, total + 1)
        next_column = 1
        end_line = None
        for index in range(offset - 1, min(offset - 1 + lines, total)):
            start_column = column - 1 if index == offset - 1 else 0
            text = all_lines[index][start_column:]
            prefix = f"{index + 1}: " if start_column == 0 else f"{index + 1}（从第 {start_column + 1} 列）: "
            if remaining <= len(prefix) + 1:
                next_offset, next_column = index + 1, start_column + 1
                break
            # Budget the JSON-escaped content, so quotes/tabs and generated
            # single-line files cannot silently blow past the output limit.
            low, high = 0, min(len(text), remaining)
            while low < high:
                middle = (low + high + 1) // 2
                if len(json.dumps(prefix + text[:middle], ensure_ascii=False)) <= remaining:
                    low = middle
                else:
                    high = middle - 1
            taken = low
            content.append(prefix + text[:taken])
            remaining -= len(json.dumps(prefix + text[:taken], ensure_ascii=False))
            end_line = index + 1
            if taken < len(text):
                next_offset, next_column = index + 1, start_column + taken + 1
                break
            next_offset, next_column = index + 2, 1
        has_more = next_offset <= total
        metadata = {
            "path": str(p), "encoding": encoding, "start_line": offset, "start_column": column,
            "end_line": end_line, "total_lines": total, "has_more": has_more,
            "next_offset": next_offset if has_more else None,
            "next_column": next_column if has_more else None,
        }
        data = {**metadata, "content": "\n".join(content),
                "note": "行号和列位置前缀仅供定位，不属于源码；edit_file 的 old_string 不要包含这些前缀。"}
        return ToolResult(json.dumps(data, ensure_ascii=False, indent=2))
    except UnicodeDecodeError as exc:
        return ToolResult.error(
            f"文件编码解码失败: {p}；按 {encoding} 解码时在字节位置 {exc.start} 失败。"
            "支持 UTF-8，以及带 BOM 的 UTF-16/UTF-32；该文件可能使用其他编码或不是文本文件。",
            "UNSUPPORTED_ENCODING",
        )
    except Exception as e:
        return ToolResult.error(f"读取失败: {e}")


def _read_image(path: str = "", paths: list[str] | None = None, context=None) -> str | ToolResult:
    """读取原始附件引用；发送时统一按每张 8192 块的预算处理，不合并。"""
    from ..llm.vision_image import MAX_IMAGES_PER_MESSAGE

    sources = [s for s in ([path] if path else []) + list(paths or []) if s]
    if not sources:
        return ToolResult.error("请提供 path 或 paths")
    if len(sources) > MAX_IMAGES_PER_MESSAGE:
        return ToolResult.error(f"一次最多读取 {MAX_IMAGES_PER_MESSAGE} 张图片；请分批读取")

    # 解析后按内容(hash)去重：同一张图即使传了多个路径（不同文件名/别名/重复粘贴），
    # 也只发一次，避免重复视觉 token，回执文案也只列模型真正拿到的图。
    # 保留首次出现的顺序和调用方给的名字，回执不暴露 store_image 的哈希路径。
    resolved: list[Path] = []
    labels: list[str] = []
    seen: set[str] = set()
    dedup_count = 0
    for source in sources:
        try:
            if source.startswith(("http://", "https://")):
                stored = fetch_image_url(source)
                label = source
            else:
                p = resolve_project_path(source, (context or {}).get("project"))
                stored = store_image(p)
                label = Path(source).name or source
        except (ValueError, AttachmentError) as exc:
            return ToolResult.error(f"读取图片失败 {source}: {exc}")
        digest = hashlib.sha256(stored.read_bytes()).hexdigest()
        if digest in seen:
            dedup_count += 1
            continue
        seen.add(digest)
        resolved.append(stored)
        labels.append(label)

    dedup_note = f"（{dedup_count} 张内容相同已去重）" if dedup_count else ""

    parts = [
        {"type": "image", "path": str(p), "name": label}
        for p, label in zip(resolved, labels)
    ]
    label_text = "已读取图片：" + "，".join(labels)
    return ToolResult(label_text + dedup_note, attachments=parts)


def _write_text(path: Path, content: str, recorder) -> None:
    before = recorder.capture_before(path) if recorder is not None else None
    try:
        # Share edit_file's byte-preserving writer, avoiding the OS-dependent
        # newline translation previously performed by text-mode open().
        _write_edited_bytes(path, content.encode("utf-8"))
    finally:
        if recorder is not None:
            recorder.capture_after(path, before)


def _change_statistics(before: bytes, after: bytes) -> dict:
    try:
        if b"\0" in before or b"\0" in after:
            raise UnicodeError
        text = after.decode("utf-8")
        result = compare_text(before.decode("utf-8"), text)
        return {**{key: result[key] for key in ("added_chars", "deleted_chars", "note")},
                "current_chars": len(text.replace("\r\n", "\n").replace("\r", "\n"))}
    except UnicodeError:
        return {"added_chars": None, "deleted_chars": None, "current_chars": None,
                "note": "非 UTF-8 文本，无法统计字符变更"}


def _change_line(change: dict) -> str:
    label = {"added": "新增", "modified": "修改"}[change["status"]]
    text = f"{label}：{change['path']}"
    if change["added_chars"] is not None:
        text += f"（新增 {change['added_chars']}、删除 {change['deleted_chars']} 字符）"
    if change.get("current_chars") is not None:
        text += f"；文件正文共 {change['current_chars']} 字符"
    if change["note"]:
        text += f"；{change['note']}"
    return text


def _context_size_note(path: Path, content: bytes, context) -> str:
    root = (context or {}).get("context_root")
    if not root or not path.resolve().is_relative_to(Path(root).resolve()):
        return ""
    from ..memory.context_files import length_note
    try:
        note = length_note(path.name, content.decode("utf-8"),
                           summary=path.resolve() == (Path(root) / "summary.md").resolve())
    except ValueError as exc:
        raise ValueError(f"{exc} 本次内容尚未写入。") from exc
    return f"\n提示：{note}" if note else ""


def _write_file(path: str, content: str, context=None) -> str | ToolResult:
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return ToolResult.error(str(exc))
    if write_blocked(p) and not _is_memory_document(p, (context or {}).get("project")):
        return ToolResult.error(f"不允许修改 selp-agent 自身程序目录: {p}")
    if _is_user_instructions_path(p):
        return ToolResult.error(f"不允许修改用户指令文件: {p}")
    try:
        size_note = _context_size_note(p, content.encode("utf-8"), context)
    except ValueError as exc:
        return ToolResult.error(str(exc), "CONTENT_TOO_LARGE")
    recorder = (context or {}).get("change_recorder")
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        existed = p.exists()
        original = p.read_bytes() if existed else b""
        _write_text(p, content, recorder)
        change = {"path": str(p), "status": "modified" if existed else "added",
                  **_change_statistics(original, content.encode("utf-8"))}
        return ToolResult("已更新以下文件：\n" + _change_line(change) + size_note)
    except Exception as e:
        return ToolResult.error(f"写入失败: {e}")


def _replace_file_text(content: str, old: str, new: str, replace_all: bool) -> str:
    """Reuse exact-match rules while retaining untouched line endings."""
    def normalise(text: str) -> str:
        return text.replace("\r\n", "\n").replace("\r", "\n")
    old, new = normalise(old), normalise(new)
    replace_text(normalise(content), old, new, replace_all)
    if old == new:
        return content
    first_ending = re.search(r"\r\n|\r|\n", content)
    ending = first_ending.group() if first_ending else "\n"
    pattern = r"(?:\r\n|\r|\n)".join(re.escape(line) for line in old.split("\n"))
    return re.sub(pattern, lambda _: new.replace("\n", ending), content, count=0 if replace_all else 1)


def _prepare_file_edits(edits: list[dict], project) -> tuple[dict[Path, bytes | None], dict[Path, bytes]]:
    before: dict[Path, bytes | None] = {}
    contents: dict[Path, str] = {}
    for number, edit in enumerate(edits, 1):
        label = str(edit.get("path") or "").strip() or "未指定文件"
        try:
            if label == "未指定文件":
                raise ValueError("path 不能为空")
            path = resolve_project_path(label, project)
            if write_blocked(path) and not _is_memory_document(path, project):
                raise ValueError(f"不允许修改 selp-agent 自身程序目录: {path}")
            if _is_user_instructions_path(path):
                raise ValueError(f"不允许修改用户指令文件: {path}")
            if path.is_dir():
                raise ValueError(f"路径是目录: {path}")
            if path not in before:
                before[path] = path.read_bytes() if path.exists() else None
                contents[path] = before[path].decode("utf-8") if before[path] is not None else ""
            old, new = edit["old_string"], edit["new_string"]
            if old == "":
                if contents[path] not in {"", "\ufeff"}:
                    raise ValueError("old_string 为空时只能创建新文件或初始化空文件")
                contents[path] += new
            else:
                if before[path] is None and contents[path] == "":
                    raise ValueError(f"文件不存在: {path}")
                contents[path] = _replace_file_text(contents[path], old, new, edit.get("replace_all", False))
        except (ValueError, OSError) as exc:
            raise ValueError(f"第 {number} 处编辑（{label}）：{exc}") from exc
    after = {path: content.encode("utf-8") for path, content in contents.items()}
    for path in after:
        for parent in path.parents:
            if parent.is_file() or parent in after:
                raise ValueError(f"父路径是文件，不能创建子文件: {parent}")
    return before, after


def _write_edited_bytes(path: Path, content: bytes) -> None:
    """Replace one file completely, preserving bytes and existing permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".selp-edit-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(content)
        if path.exists():
            os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
        os.replace(temporary, path)
    finally:
        temporary_path = Path(temporary)
        if temporary_path.exists():
            # A failed replacement of a read-only Windows file must not leave
            # behind the read-only temporary copy we created.
            temporary_path.chmod(stat.S_IWRITE | stat.S_IREAD)
            temporary_path.unlink()


def _edit_file(edits: list[dict], context=None) -> ToolResult:
    context = context or {}
    cancelled = context.get("cancelled") or {}
    if cancelled.get("value"):
        return ToolResult("编辑已取消，未修改任何文件。", code=CODE_CANCELLED)
    try:
        if not edits:
            raise ValueError("edits 不能为空")
        before, after = _prepare_file_edits(edits, context.get("project"))
        size_notes = "".join(_context_size_note(path, content, context) for path, content in after.items())
    except (ValueError, OSError) as exc:
        return ToolResult.error(f"编辑校验失败：{exc}\n未修改任何文件。", "EDIT_VALIDATION_FAILED")
    changes = [
        {"path": str(path), "status": "added" if before[path] is None else "modified",
         **_change_statistics(before[path] or b"", content)}
        for path, content in after.items() if content != before[path]
    ]
    if not changes:
        return ToolResult("无需修改。")
    applied: list[dict] = []
    recorder = context.get("change_recorder")

    def summary() -> str:
        return "\n".join(_change_line(change) for change in applied)

    for change in changes:
        path = Path(change["path"])
        if cancelled.get("value"):
            text = "编辑已取消。" + ("\n已完成以下文件：\n" + summary() if applied else "未修改任何文件。")
            return ToolResult(text, code=CODE_CANCELLED)
        try:
            current = path.read_bytes() if path.exists() else None
            if current != before[path]:
                raise ValueError("文件在编辑校验后发生变化，请重新读取后提交编辑")
            captured = recorder.capture_before(path) if recorder is not None else None
            try:
                _write_edited_bytes(path, after[path])
                applied.append(change)
            finally:
                if recorder is not None:
                    recorder.capture_after(path, captured)
        except (ValueError, OSError) as exc:
            text = f"写入失败：{path}：{exc}"
            text += "\n已完成以下文件：\n" + summary() if applied else "\n未修改任何文件。"
            return ToolResult.error(text, "EDIT_APPLY_FAILED")
    return ToolResult("已更新以下文件：\n" + summary() + size_notes)


def _list_files(path: str = ".", context=None) -> str | ToolResult:
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return ToolResult.error(str(exc))
    if not p.is_dir():
        return ToolResult.error(f"不是目录: {p}")
    items = sorted(os.listdir(p))
    lines = []
    for name in items[:50]:
        fp = p / name
        tag = "/" if fp.is_dir() else ""
        lines.append(f"  {name}{tag}")
    return f"{p}/:\n" + "\n".join(lines)


def _delete_file(path: str, context=None):
    root = (context or {}).get("context_root")
    if not root:
        return ToolResult.error("delete_file 只用于维护本会话交接文档")
    target = Path(path).expanduser()
    target = (target if target.is_absolute() else Path(root) / target).resolve()
    if not target.is_relative_to(Path(root).resolve()) or target.suffix.lower() != ".md" or target.name == "summary.md":
        return ToolResult.error("只能删除本会话交接目录中的附录 Markdown，不能删除 summary.md")
    if target.is_file():
        target.unlink()
    return ToolResult(f"已删除交接文档：{target}；请同时更新引用")


def register_file_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(name="delete_file", description="删除本会话交接目录中的附录 Markdown 文件；需同时更新引用，不用于业务文件。",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}, handler=_delete_file))
    registry.register(ToolDef(
        name="read_file",
        description="按行读取 UTF-8 文本，默认 200 行、最多 500 行和约 20000 字符。返回绝对路径、真实行号、总行数及续读位置。"
                    "has_more=true 时保持 path 不变，按 next_offset 和 next_column 继续读取；超长单行也可续读。行号前缀不是源码。",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "lines": {"type": "integer", "minimum": 1, "maximum": 500, "default": 200, "description": "本次最多读取多少行"},
                "offset": {"type": "integer", "minimum": 1, "description": "起始行号，从 1 开始", "default": 1},
                "column": {"type": "integer", "minimum": 1, "description": "起始行内的字符位置，从 1 开始；续读超长行时传 next_column", "default": 1},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=_read_file,
    ))
    registry.register(ToolDef(
        name="read_image",
        description=(
            "读取一张或多张图片并把图片内容交给模型查看。paths 是图片路径数组（最多 30 张），"
            "单张就传只有一个元素的数组；每项均可是本地路径或 http(s) 图片 URL；"
            "PNG/JPEG/WebP/GIF/BMP，单张最大 20 MB。"
            "多张图片按顺序逐张发送；每张预算内保留原图，超过 8192 个 32×32 像素块时等比缩小。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "description": "图片路径或 URL 数组，最多 30 张；单张传 [\"xxx\"]"},
            },
            "required": ["paths"],
            "additionalProperties": False,
        },
        handler=_read_image,
    ))
    registry.register(ToolDef(
        name="write_file",
        description="创建或整体覆盖文件；局部代码修改使用 edit_file，可一次提交多处替换。详细记忆资料可保存为 read_memory 返回的 documents_dir 下的 .md 文件。",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "content": {"type": "string", "description": "文件内容"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        handler=_write_file,
    ))
    registry.register(ToolDef(
        name="edit_file",
        description=(
            '参数格式：{"path":"src/example.ts","edits":[{"old_string":"原文","new_string":"新文"}]}。'
            "path 写在顶层作为默认文件，edits 每一项可自带 path 覆盖它；只改一个文件时只写顶层 path 即可。"
            "edits 必填且至少一项；通过 edits 数组一次编辑一个或多个文件，同一文件可出现多次，"
            "每组 old_string/new_string 按数组顺序在内存中替换，后续编辑匹配前面编辑完成后的内容。"
            "每个 old_string 默认必须唯一匹配；replace_all=true 可替换该段文本的全部匹配。"
            "old_string 为空只能创建新文件或初始化空文件，new_string 为空表示删除匹配文本。"
            "全部编辑和路径校验成功后，每个文件一次写入；任何一处匹配失败都不写入，并返回编辑序号和原因。"
            "相对 path 以当前项目主目录为基准；辅助项目可传绝对路径。old_string 不要包含 read_file 的行号前缀。"
            "详细记忆资料可编辑 read_memory 返回的 documents_dir 下的 .md 文件。"
            "写入失败或取消时会说明已完成哪些文件；成功返回中文新增/修改清单。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "description": "默认文件路径，供 edits 里没写 path 的项使用；只改一个文件时写在这里即可",
                },
                "edits": {
                    "type": "array",
                    "minItems": 1,
                    "description": "按顺序执行的编辑列表，必填。每项提供 old_string、new_string，可选的 path 覆盖顶层默认值。",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "minLength": 1, "description": "本项编辑的文件路径；省略时使用顶层 path"},
                            "old_string": {"type": "string", "description": "要替换的原文，提供足够上下文使其唯一匹配"},
                            "new_string": {"type": "string", "description": "替换后的新文本，空字符串表示删除匹配文本"},
                            "replace_all": {"type": "boolean", "default": False, "description": "是否替换该段原文的全部匹配"},
                        },
                        "required": ["old_string", "new_string"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["edits"],
            "additionalProperties": False,
        },
        handler=_edit_file,
    ))
    registry.register(ToolDef(
        name="list_files",
        description="列出指定目录的直接子项，不递归；path 默认是当前项目主目录。目录名以 / 结尾，按名称排序，最多返回前 50 项。"
                    "查找深层文件或更多结果使用 glob_files。",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目录路径"},
            },
            "required": [],
            "additionalProperties": False,
        },
        handler=_list_files,
    ))
