"""search: 基于 ripgrep 的快速文件查找工具"""

import base64
import json
import subprocess
import tempfile
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from .base import ToolDef, ToolRegistry, ToolResult
from ..config import resolve_project_path
from ..process_utils import popen_group_options, terminate_process_tree

# ripgrep 二进制路径（项目自带，无需用户安装）
_VENDOR_DIR = Path(__file__).parent.parent / "vendor"
_RG_PATH = _VENDOR_DIR / "rg.exe"
_SUBPROCESS_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MAX_PAGE_CHARS = 20_000
_MAX_LINE_CHARS = 4_000
_MAX_PAGE_SIZE = 500

# 默认排除的高噪音目录：依赖、构建产物、版本控制、虚拟环境等。
# 这些目录体积大、命中多、几乎不会是用户要找的源码，扫它们是大范围搜索超时的主因。
# 用 --glob 排除而非依赖 .gitignore：即使 respect_ignore=false 也照样生效。
DEFAULT_EXCLUDE_DIRS = (
    "node_modules", ".git", "dist", "build", "out", "target",
    "__pycache__", "venv", ".venv", ".pytest_cache", ".idea", ".vscode",
)
# 每个目录要排除两条：目录内容和目录本身。
# 只写 !**/<dir>/** 时 rg 仍会尝试进入该目录，遇到无权限目录（如锁住的 .pytest_cache）
# 就会抛 IO error 并以退出码 2 让整次搜索失败；补上 !**/<dir> 才是彻底绕开。
DEFAULT_EXCLUDE_GLOBS = tuple(
    pattern
    for d in DEFAULT_EXCLUDE_DIRS
    for pattern in (f"!**/{d}/**", f"!**/{d}")
)
# 给工具描述/提示词用的可读清单，和实际排除规则同源，避免两处不同步。
DEFAULT_EXCLUDE_DESC = "、".join(DEFAULT_EXCLUDE_DIRS)


def _rg_bin() -> str:
    """返回 rg 可执行文件路径，优先使用项目 vendor 目录下的，找不到则回退到系统 PATH 中的 rg。"""
    if _RG_PATH.exists():
        return str(_RG_PATH)
    # 回退：用户 PATH 中有 rg
    return "rg"


_RG_TYPES: set[str] | None = None


def _rg_types() -> set[str]:
    """rg --type-list 声明过的类型名；取不到时返回空集，调用方会退化为 --glob。"""
    global _RG_TYPES
    if _RG_TYPES is not None:
        return _RG_TYPES
    try:
        result = subprocess.run([_rg_bin(), "--type-list"], capture_output=True, timeout=10,
                                creationflags=_SUBPROCESS_CREATION_FLAGS)
        _RG_TYPES = {line.split(":", 1)[0].strip() for line in result.stdout.decode("utf-8", "replace").splitlines() if ":" in line}
    except (OSError, subprocess.SubprocessError):
        _RG_TYPES = set()
    return _RG_TYPES


def _rg_text(value: dict) -> str:
    if "text" in value:
        return value["text"]
    return base64.b64decode(value.get("bytes", "")).decode("utf-8", errors="replace")


def _entries(output, root: Path, mode: str) -> Iterator[dict]:
    for raw_line in output:
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            continue
        if mode == "content":
            record = json.loads(line)
            if record["type"] not in {"match", "context"}:
                continue
            data = record["data"]
            text = _rg_text(data["lines"]).rstrip("\r\n")
            yield {
                "path": str((root / _rg_text(data["path"])).resolve()),
                "line": data["line_number"],
                "kind": record["type"],
                "text": text[:_MAX_LINE_CHARS],
                "text_truncated": len(text) > _MAX_LINE_CHARS,
            }
        elif mode == "count":
            name, count = line.rsplit(":", 1)
            yield {"path": str((root / name).resolve()), "count": int(count)}
        else:
            yield {"path": str((root / line).resolve())}


def _grouped_content(shown: list[dict]) -> list[dict]:
    """把命中行按文件分组，路径只出现一次。

    同一次搜索里一个文件常命中几十行，逐条重复绝对路径是纯浪费；分组后
    路径保持绝对形式，模型可以直接拿去调 read_file，不受搜索根影响。
    """
    order: list[str] = []
    groups: dict[str, list[dict]] = {}
    for entry in shown:
        path = entry.get("path", "")
        if path not in groups:
            groups[path] = []
            order.append(path)
        item: dict = {"line": entry.get("line"), "text": entry.get("text", "")}
        # kind/text_truncated 取默认值时省略：context_lines=0 时 kind 恒为 match，
        # 未截断时 text_truncated 恒为 false，逐条写出只是重复恒定值。
        if entry.get("kind") == "context":
            item["kind"] = "context"
        if entry.get("text_truncated"):
            item["text_truncated"] = True
        groups[path].append(item)
    return [{"path": path, "matches": groups[path]} for path in order]


def _render_page(metadata: dict, shown: list[dict], mode: str) -> str:
    """渲染一页结果；content 模式按文件分组，其余模式保持扁平列表。"""
    if mode == "content":
        data = {**metadata, "files": _grouped_content(shown)}
    else:
        data = {**metadata, "results": shown}
    if any(entry.get("text_truncated") for entry in shown):
        data["note"] = "部分超长行仅显示前 4000 字符；请按 path 和 line 调用 read_file 查看原文。"
    return json.dumps(data, ensure_ascii=False, indent=2)


def _result_page(entries: Iterable[dict], *, root: Path, pattern: str, mode: str,
                 offset: int, head_limit: int, include_hidden: bool, respect_ignore: bool,
                 search_path: Path | None = None) -> ToolResult:
    shown: list[dict] = []
    chars = 0
    has_more = False
    for index, entry in enumerate(entries):
        if index < offset:
            continue
        size = len(json.dumps(entry, ensure_ascii=False))
        if len(shown) >= head_limit or (shown and chars + size > _MAX_PAGE_CHARS):
            has_more = True
            break
        shown.append(entry)
        chars += size
    metadata = {
        "path": str(search_path or root), "cwd": str(root), "pattern": pattern, "output_mode": mode,
        "offset": offset, "returned": len(shown), "has_more": has_more,
        "next_offset": offset + len(shown) if has_more else None,
        "include_hidden": include_hidden, "respect_ignore": respect_ignore,
    }
    while True:
        metadata.update(returned=len(shown), has_more=has_more,
                        next_offset=offset + len(shown) if has_more else None)
        text = _render_page(metadata, shown, mode)
        if len(text) <= _MAX_PAGE_CHARS:
            return ToolResult(text)
        if len(shown) <= 1:
            return ToolResult.error("单条搜索结果超过输出预算，请缩小搜索模式或目标路径。", "OUTPUT_LIMIT")
        shown.pop()
        has_more = True


def _run_search(args: list[str], root: Path, *, pattern: str, mode: str,
                offset: int, head_limit: int, include_hidden: bool, respect_ignore: bool,
                search_path: Path | None = None, use_default_exclude: bool = True,
                exclude: str | None = None, cancelled=None) -> ToolResult:
    if offset < 0 or not 1 <= head_limit <= _MAX_PAGE_SIZE:
        return ToolResult.error("offset 必须 >= 0，head_limit 必须在 1 到 500 之间。", "INVALID_ARGUMENT")
    if cancelled and cancelled.get("value"):
        return ToolResult("搜索已停止", code="CANCELLED")
    flags = ["--color", "never", "--sort", "path"]
    if include_hidden:
        flags.append("--hidden")
    if not respect_ignore:
        flags.append("--no-ignore")

    # 默认排除依赖/构建/版本目录，避免大项目根目录全量搜索超时。
    # 用 --glob 硬性排除，不受 respect_ignore / include_hidden 影响。
    exclude_flags: list[str] = []
    if use_default_exclude:
        for exclusion in DEFAULT_EXCLUDE_GLOBS:
            exclude_flags.extend(["--glob", exclusion])
    # 用户额外指定的排除模式，多个用逗号分隔。
    if exclude and exclude.strip():
        for extra in (item.strip() for item in exclude.split(",")):
            if extra:
                if "*" not in extra and "/" not in extra:
                    exclude_flags.extend(["--glob", f"!**/{extra}/**", "--glob", f"!**/{extra}"])
                else:
                    exclude_flags.extend(["--glob", f"!{extra}"])
    # rg 的 --glob 后者覆盖前者，排除规则必须放在用户 glob（如 glob_files 的 pattern）之后，
    # 否则后面的 --glob **/* 会把排除掉的文件重新包含进来。插到 '--' 前可保证最高优先级。
    if exclude_flags:
        if "--" in args:
            separator = args.index("--")
            args = [*args[:separator], *exclude_flags, *args[separator:]]
        else:
            args = [*args, *exclude_flags]
    try:
        # Spool rg output instead of accumulating an entire repository search in
        # memory. Only the requested, bounded page is returned to the model.
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                [_rg_bin(), *flags, *args], cwd=str(root), stdout=output, stderr=errors,
                **popen_group_options(),
            )
            deadline = time.monotonic() + 60
            try:
                while process.poll() is None:
                    if cancelled and cancelled.get("value"):
                        return ToolResult("搜索已停止", code="CANCELLED")
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(process.args, 60)
                    time.sleep(.05)
            finally:
                if process.poll() is None:
                    terminate_process_tree(process)
            result = process
            if result.returncode not in (0, 1):
                errors.seek(0)
                detail = errors.read(8000).decode("utf-8", errors="replace").strip()
                # rg 遇到个别无权限目录（如锁住的 .pytest_cache）会往 stderr 写
                # "IO error for operation on ..." 并以退出码 2 结束，但它已跳过该目录、
                # 继续搜完了其余路径，stdout 结果是完整可用的。这种情况不该判为失败，
                # 否则一次搜索会因一个无关目录的权限问题全盘崩掉。
                error_lines = [ln for ln in detail.splitlines() if ln.strip()]
                if not (result.returncode == 2 and error_lines
                        and all("IO error for operation on" in ln for ln in error_lines)):
                    return ToolResult.error(f"搜索失败（退出码 {result.returncode}）: {detail or '无错误输出'}",
                                            "SEARCH_ERROR")
            output.seek(0)
            return _result_page(_entries(output, root, mode), root=root, pattern=pattern, mode=mode,
                                offset=offset, head_limit=head_limit,
                                include_hidden=include_hidden, respect_ignore=respect_ignore, search_path=search_path)
    except FileNotFoundError:
        return ToolResult.error("ripgrep (rg) 未找到，请确保 rg.exe 在 vendor/ 目录或系统 PATH 中。", "RG_NOT_FOUND")
    except subprocess.TimeoutExpired:
        return ToolResult.error("搜索超时（60秒）；本次没有取得完整结果，请缩小搜索范围。", "TIMEOUT")


def _glob_files(pattern: str, path: str = ".", offset: int = 0, head_limit: int = 200,
                include_hidden: bool = False, respect_ignore: bool = True,
                use_default_exclude: bool = True, exclude: str | None = None, context=None) -> ToolResult:
    """所有相对 glob 均相对于指定的搜索根目录；path 省略时用当前项目主目录。"""
    path = (path or "").strip() or "."
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return ToolResult.error(str(exc))
    if not p.is_dir():
        return ToolResult.error(f"不是目录: {p}")

    return _run_search(["--files", "--glob", pattern, "--", "."], p,
                       pattern=pattern, mode="files_with_matches", offset=offset, head_limit=head_limit,
                       include_hidden=include_hidden, respect_ignore=respect_ignore,
                       use_default_exclude=use_default_exclude, exclude=exclude,
                       cancelled=(context or {}).get("cancelled"))


def _grep_files(
    pattern: str,
    path: str,
    file_type: str | None = None,
    glob: str | None = None,
    output_mode: str = "files_with_matches",
    ignore_case: bool = False,
    context_lines: int = 0,
    head_limit: int = 50,
    offset: int = 0,
    include_hidden: bool = False,
    respect_ignore: bool = True,
    use_default_exclude: bool = True,
    exclude: str | None = None,
    context=None,
) -> ToolResult:
    """通过 ripgrep 按文件内容搜索。"""
    if not path.strip():
        return ToolResult.error("path 不能为空；请明确指定搜索目录或文件。", "INVALID_ARGUMENT")
    try:
        p = resolve_project_path(path, (context or {}).get("project"))
    except ValueError as exc:
        return ToolResult.error(str(exc))
    if not p.exists():
        return ToolResult.error(f"路径不存在: {p}")

    root = p if p.is_dir() else p.parent
    target = "." if p.is_dir() else f"./{p.name}"
    args = ["--with-filename"]

    # 输出模式
    if output_mode == "content":
        args.extend(["--json", "--line-number"])
    elif output_mode == "count":
        args.append("--count")
    else:
        args.append("--files-with-matches")

    # 大小写不敏感
    if ignore_case:
        args.append("-i")

    # 上下文行数
    if output_mode == "content" and context_lines > 0:
        args.extend(["-C", str(context_lines)])

    # 按文件类型过滤；rg 不认识的类型名（yml、tsx、rs 等）转成 --glob，避免直接报错
    if file_type:
        kind = file_type.strip().lower().lstrip(".")
        if kind in _rg_types():
            args.extend(["--type", kind])
        else:
            args.extend(["--glob", f"*.{kind}"])
    if glob:
        args.extend(["--glob", glob])

    args.extend(["--", pattern, target])
    return _run_search(args, root, pattern=pattern, mode=output_mode,
                       offset=offset, head_limit=head_limit,
                       include_hidden=include_hidden, respect_ignore=respect_ignore, search_path=p,
                       use_default_exclude=use_default_exclude, exclude=exclude,
                       cancelled=(context or {}).get("cancelled"))


def register_search_tools(registry: ToolRegistry) -> None:
    page_properties = {
        "offset": {"type": "integer", "minimum": 0, "default": 0,
                   "description": "从第几条结果开始（从 0 开始）；续查传上次的 next_offset，其他搜索参数保持一致。"},
        "head_limit": {"type": "integer", "minimum": 1, "maximum": _MAX_PAGE_SIZE,
                       "description": "本页的全局条目上限（不是每个文件的上限）；还受 20000 字符预算限制，以 has_more/next_offset 判断是否需要续查。"},
        "include_hidden": {"type": "boolean", "default": False, "description": "是否搜索隐藏文件和目录；.git 默认由 use_default_exclude 排除。"},
        "respect_ignore": {"type": "boolean", "default": True, "description": "是否遵循 .gitignore 等忽略规则；调查被忽略的配置或文件时可设为 false。"},
        "use_default_exclude": {"type": "boolean", "default": True, "description": f"是否排除依赖/构建/版本目录（{DEFAULT_EXCLUDE_DESC}）。默认开启，避免大项目全量搜索超时；只有确实要搜这些目录时才关掉。"},
        "exclude": {"type": "string", "description": "额外排除的目录名或 glob，多个用逗号分隔，如 vendor,.cache,*.min.js。默认排除列表之外再叠加。"},
    }
    registry.register(ToolDef(
        name="glob_files",
        description="按文件名模式快速查找文件，支持 glob 通配符（**/*.py, src/**/*.ts, *.json 等）。"
                    "pattern 相对于 path，不受安装目录影响。返回绝对路径、has_more 和 next_offset；默认每页 200 条。"
                    f"默认排除高噪音目录（{DEFAULT_EXCLUDE_DESC}），可用 use_default_exclude 关闭。",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Glob 匹配模式，如 **/*.py, src/**/*.ts, *.json, tests/**/test_*.py",
                },
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "description": "搜索根目录；相对路径以当前项目主目录为基准，主目录传 .，辅助项目传其目录；省略时用当前项目主目录。",
                },
                **page_properties,
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
        handler=_glob_files,
    ))

    registry.register(ToolDef(
        name="grep_files",
        description="按文件内容搜索，支持正则表达式。"
                    "content 按文件分组返回 files: [{path, matches: [{line, text}]}]，path 是绝对路径，可直接传给 read_file；"
                    "带 context_lines 时上下文行才有 kind=context，行被截断时才有 text_truncated。默认每页 50 条。"
                    "结果按路径排序，head_limit 是全局条目上限（包含上下文行）；has_more=true 时不能视为完整结果。"
                    f"默认排除高噪音目录（{DEFAULT_EXCLUDE_DESC}），可用 use_default_exclude 关闭，exclude 可追加排除。",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "搜索的正则表达式模式",
                },
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "description": "必传的搜索目录或文件；相对路径以当前项目主目录为基准，主目录传 .，辅助项目传其目录。",
                },
                "file_type": {
                    "type": "string",
                    "description": "文件类型过滤，如 py, js, ts, rust, go, java, markdown, json, yaml, toml 等；也接受 yml、tsx、jsx、rs，会自动转换",
                },
                "glob": {
                    "type": "string",
                    "description": "额外的文件名 glob 过滤，如 *test* 或 **/*.ts；与 file_type 可同时使用",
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
                    "minimum": 0,
                    "maximum": 20,
                    "description": "每处匹配前后各显示的上下文行数，默认 0，仅在 content 模式下有效；取消超过 20 会自动截断到 20，返回值中会注明；需要更多上下文时，根据搜索返回的文件和行号使用 read_file 读取。",
                    "default": 0,
                },
                **page_properties,
            },
            "required": ["pattern", "path"],
            "additionalProperties": False,
        },
        handler=_grep_files,
    ))
