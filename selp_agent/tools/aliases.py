"""工具参数别名归一化：在 schema 校验之前把模型常用的别称改成规范名。

约定：
- 只消费本文件显式登记过的别名；未登记的键原样交给 schema 报错，避免把拼写错误静默吞掉。
- 归一化只改参数形状，不放宽 schema；``additionalProperties: false`` 保持原样。
- 返回值三元组 ``(参数, 错误信息, 提示信息)``；错误信息非空时由调用方按参数错误处理。
"""

from __future__ import annotations

from typing import Any

# 与 grep_files schema 中的 context_lines 上限保持一致
MAX_CONTEXT_LINES = 20

# 顶层键别名：工具名 -> {别名: 规范名}
TOP_LEVEL_ALIASES: dict[str, dict[str, str]] = {
    # Claude Code 的 Read 工具用 limit 表示读取行数
    "read_file": {"limit": "lines", "max_lines": "lines", "num_lines": "lines"},
    "edit_file": {"file_path": "path"},
    "write_file": {"file_path": "path"},
}

# edit_file 单项编辑内的别名：Claude Code / Cursor 的习惯写法
EDIT_ITEM_ALIASES: dict[str, str] = {
    "old_str": "old_string",
    "new_str": "new_string",
    "old_text": "old_string",
    "new_text": "new_string",
    "old": "old_string",
    "new": "new_string",
    "file_path": "path",
}

# ripgrep 类型名与模型常用写法的对应关系（rg 不认识 yml、tsx、rs）
RG_TYPE_ALIASES: dict[str, str] = {
    "yml": "yaml",
    "tsx": "ts",
    "jsx": "js",
    "rs": "rust",
}


def _apply_aliases(arguments: dict, aliases: dict[str, str]) -> dict:
    """把别名键改名成规范键；规范键已存在时以规范键为准，别名直接丢弃。"""
    if not aliases:
        return arguments
    for alias, canonical in aliases.items():
        if alias not in arguments:
            continue
        value = arguments.pop(alias)
        if canonical not in arguments:
            arguments[canonical] = value
    return arguments


def normalize_arguments(
    tool: str,
    arguments: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, list[str]]:
    """归一化一个工具的调用参数，供 ToolRegistry 在 schema 校验前调用。"""
    args = dict(arguments or {})
    notes: list[str] = []
    args = _apply_aliases(args, TOP_LEVEL_ALIASES.get(tool, {}))
    if tool == "edit_file":
        args, error = _normalize_edit_file(args)
        if error:
            return args, error, notes
    elif tool == "read_file":
        # lines 上限 500，超出时截断并在结果里注明，不直接判参数错误
        value = args.get("lines")
        if isinstance(value, int) and not isinstance(value, bool) and value > 500:
            args["lines"] = 500
            notes.append(f"lines 已从 {value} 截断为 500（工具上限），has_more=true 时可继续读取。")
    elif tool == "grep_files":
        _clamp_context_lines(args, notes)
        file_type = args.get("file_type")
        if isinstance(file_type, str):
            canonical = RG_TYPE_ALIASES.get(file_type.strip().lower())
            if canonical:
                args["file_type"] = canonical
    elif tool == "plan":
        _normalize_plan(args, notes)
    return args, "", notes


def normalize_extension_arguments(
    extension: str,
    tool: str,
    arguments: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, list[str]]:
    """归一化扩展工具参数，供 ExtensionRegistry 在 schema 校验前调用。"""
    args = dict(arguments or {})
    if extension == "browser":
        # 模型常只传 tab_id 就调用 tabs，按最常见的“列出标签”处理
        if tool == "tabs" and not str(args.get("action") or "").strip():
            args["action"] = "list"
    return args, "", []


def _normalize_edit_file(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """把顶层 path / 顶层单条编辑 / 项内别名统一成 edits 数组。"""
    default_path = args.pop("path", "")
    default_path = default_path.strip() if isinstance(default_path, str) else ""

    edits = args.get("edits")
    if isinstance(edits, list) and edits:
        normalized: list[Any] = []
        for item in edits:
            if isinstance(item, dict):
                normalized.append(_apply_aliases(dict(item), EDIT_ITEM_ALIASES))
            else:
                normalized.append(item)
        args["edits"] = normalized
    else:
        # 顶层直接给 old_string/new_string 的写法：组装成单条编辑
        single: dict[str, Any] = {}
        for key in ("old_string", "new_string", "replace_all"):
            if key in args:
                single[key] = args.pop(key)
        for alias in EDIT_ITEM_ALIASES:
            if alias in args:
                single[alias] = args.pop(alias)
        single = _apply_aliases(single, EDIT_ITEM_ALIASES)
        if "old_string" in single or "new_string" in single or "path" in single:
            args["edits"] = [single]

    items = args.get("edits")
    if isinstance(items, list):
        missing: list[int] = []
        for number, item in enumerate(items, 1):
            if not isinstance(item, dict):
                continue
            if str(item.get("path") or "").strip():
                continue
            if default_path:
                item["path"] = default_path
            else:
                missing.append(number)
        if missing:
            where = "、".join(f"第 {number} 处" for number in missing)
            return args, (
                f"{where}编辑缺少 path。"
                '可以在顶层写一次 path 作为默认值：{"path":"src/example.ts","edits":[{"old_string":"原文","new_string":"新文"}]}；'
                "也可以每项各自写 path。"
            )
    return args, ""


def _normalize_plan(args: dict[str, Any], notes: list[str]) -> None:
    """action / status 的大小写和空白容易写飘，先归一化再过 schema。

    模型常直接给 plan_name + steps 而漏 action（description 里的“可选”被当成可省略）。
    这里只在 action 缺失时按唯一可行的语义补齐：有 plan_name 只能是 create，
    只有 steps 只能是 update；补齐事实回写到结果里，不静默改意图。
    """
    action = args.get("action")
    if isinstance(action, str):
        args["action"] = action.strip().lower()
    elif action is None:
        inferred = ""
        if str(args.get("plan_name") or "").strip():
            inferred = "create"
        elif isinstance(args.get("steps"), list):
            inferred = "update"
        if inferred:
            args["action"] = inferred
            notes.append(f"action 未传，已按 {inferred} 处理。")
    steps = args.get("steps")
    if not isinstance(steps, list):
        return
    for step in steps:
        if not isinstance(step, dict):
            continue
        if isinstance(step.get("status"), str):
            step["status"] = step["status"].strip().lower()
        if isinstance(step.get("id"), str):
            step["id"] = step["id"].strip()
        if isinstance(step.get("name"), str):
            step["name"] = step["name"].strip()


def _clamp_context_lines(args: dict[str, Any], notes: list[str]) -> None:
    value = args.get("context_lines")
    if isinstance(value, int) and not isinstance(value, bool) and value > MAX_CONTEXT_LINES:
        args["context_lines"] = MAX_CONTEXT_LINES
        notes.append(
            f"context_lines 已从 {value} 截断为 {MAX_CONTEXT_LINES}（工具上限）；"
            "需要更多上下文请按返回的 path 和行号用 read_file 查看原文。"
        )
