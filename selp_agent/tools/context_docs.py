"""交接资料只通过当前会话的快照访问，压缩期间的草稿仅存在于内存中。"""
from __future__ import annotations

import json
from typing import Callable

import yaml

from ..memory.context_files import (
    DESCRIPTION_MAX_CHARS, character_count, document_index, document_path, length_note, parse_document,
)
from ..text_edit import replace_text
from .base import ToolDef, ToolRegistry, ToolResult


def _object(properties, *required):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


_STRING = {"type": "string"}
_UPDATE = _object({
    "name": _STRING,
    "action": {"type": "string", "enum": ["create", "edit", "replace", "delete"]},
    "description": _STRING,
    "content": _STRING,
    "edits": {"type": "array", "minItems": 1, "items": _object(
        {"old_string": _STRING, "new_string": _STRING}, "old_string", "new_string")},
}, "name", "action")


def register_context_reader(registry: ToolRegistry, load: Callable[[], dict[str, str]]) -> None:
    def read_context_docs(names=None):
        docs = load()
        if not names:
            return json.dumps(document_index(docs), ensure_ascii=False)
        try:
            result = {name: docs[name if name == "summary.md" else document_path(name)] for name in names}
        except (ValueError, KeyError) as exc:
            return ToolResult.error(f"请用 summary.md 或索引中的附录文件名：{exc}")
        return json.dumps(result, ensure_ascii=False)

    registry.register(ToolDef(
        "read_context_docs",
        "按需读取本会话交接资料。省略 names 查看事项索引，传文件名数组读取 summary.md 或附录。整理期间可查看暂存内容。信息足够时不查询。",
        _object({"names": {"type": "array", "items": _STRING, "uniqueItems": True}}),
        read_context_docs,
    ))


def register_session_docs(registry: ToolRegistry, memory, session_id: str) -> None:
    def load():
        active = memory._active_context(session_id)
        return memory.store.compactions.files.documents(active["context_version_hash"]) if active else {}

    register_context_reader(registry, load)
    if getattr(memory, "parent_session_id", ""):
        return

    def correct_context(name, old_string, new_string, reason):
        store = memory.store.compactions
        base = store.active(session_id)
        if not base:
            return ToolResult.error("本会话没有已提交的交接资料")
        if not reason.strip() or old_string == new_string:
            return ToolResult.error("请说明纠错依据并提供实际修改")
        try:
            path = "summary.md" if name == "summary.md" else document_path(name)
            docs = store.files.documents(base["context_version_hash"])
            docs[path] = replace_text(docs[path], old_string, new_string)
            version, warnings = store.files.snapshot(docs)
        except (KeyError, ValueError) as exc:
            return ToolResult.error(f"纠错未生效，请核对文件名和原文：{exc}")
        anchor = memory.store.fetchone("SELECT MAX(id) FROM messages WHERE session_id=?", (session_id,))[0]
        cid = store.begin(session_id, None, base["source_from_message_id"], base["source_until_message_id"],
                          anchor, base["model_id"], memory.run_id, base_id=base["id"])
        try:
            store.add_message(cid, "system", "notice", f"纠正 {path}。依据：{reason}")
            store.finish(cid, "completed", version)
        except Exception as exc:
            store.finish(cid, "failed", error=str(exc))
            raise
        memory.context_corrected = True
        return "\n".join([f"已纠正 {path}。", *warnings])

    registry.register(ToolDef(
        "correct_context",
        "仅当用户要求修正交接资料，或有明确证据证明记录错误时，精确替换 summary.md 或已有附录中的唯一片段并说明依据。禁止日常维护或记录进度。",
        _object({key: _STRING for key in ("name", "old_string", "new_string", "reason")},
                "name", "old_string", "new_string", "reason"),
        correct_context,
    ))


class Draft:
    def __init__(self, files, version):
        self.files = files
        self.original = files.documents(version)
        self.docs = self.original.copy()
        self.version = None
        self.warnings = []
        self.summary_staged = False

    def tools(self, final_only: bool) -> ToolRegistry:
        registry = ToolRegistry()
        if not final_only:
            register_context_reader(registry, lambda: self.docs)
            registry.register(ToolDef(
                "update_context_doc",
                "一次暂存一个文件，同轮可多次调用。不同文件独立生效。name 为 summary.md 或附录文件名。"
                f"create 新建、replace 整篇替换，传 content，附录另传 description（超出 {DESCRIPTION_MAX_CHARS} 字符自动截取，自动生成 YAML）。"
                "summary.md 可直接 replace。edit 传 edits 精确替换唯一片段，任一处失败整份不变。delete 仅用于附录。",
                _UPDATE, self.update,
            ))
        registry.register(ToolDef(
            "finish_compaction",
            "提交主摘要和全部暂存资料。仅本次已暂存主摘要时可省略 summary。"
            "附录链接写成 [标题](documents/文件名.md)。成功即结束。",
            _object({"summary": {
                "type": "string",
                "description": "接手所需的完整 Markdown 主摘要。已收尾的工作只写一小段结果和验证范围。"
                               "保留当前任务的目标、约束和进度。暂停事项仅写结论、恢复条件和必要的附录链接。",
            }}), self.finish,
        ))
        return registry

    def update(self, name, action, content=None, description=None, edits=None):
        if self.version:
            return ToolResult.error("finish_compaction 必须放在最后，请重新提交本次修改")
        summary = name == "summary.md"
        try:
            path = name if summary else document_path(name)
            original = self.docs.get(path)
            if action != "edit" and edits is not None:
                raise ValueError("只有 edit 可以传 edits")
            if action in {"delete", "edit"} and (content is not None or description is not None):
                raise ValueError(f"{action} 不接受 content 和 description")
            if summary and description is not None:
                raise ValueError("主摘要不需要 description")
            if action == "create" and original is not None:
                raise ValueError("文件已存在")
            if original is None and action != "create" and not (summary and action == "replace"):
                raise ValueError("文件不存在")
            if action == "delete":
                if summary:
                    raise ValueError("不能删除主摘要")
                del self.docs[path]
                return f"已暂存删除 {name}"
            if action == "edit":
                if not edits:
                    raise ValueError("edit 需要 edits")
                text = original
                for i, edit in enumerate(edits, 1):
                    try:
                        text = replace_text(text, edit["old_string"], edit["new_string"])
                    except ValueError as exc:
                        raise ValueError(f"第 {i} 处编辑失败，{exc}") from exc
            else:
                if not content or not content.strip():
                    raise ValueError("请提供非空 content")
                text = content.strip()
                if not summary:
                    meta = yaml.safe_dump({"description": description}, allow_unicode=True)
                    text = f"---\n{meta}---\n\n{text}\n"
            note = ""
            if summary:
                text = text.strip()
                if not text:
                    raise ValueError("主摘要不能为空")
            else:
                normalized, _ = parse_document(path, text)
                if normalized != text:
                    note = f"简介已截取至 {DESCRIPTION_MAX_CHARS} 字符以内。"
                    text = normalized
                if any(other != path and other.casefold() == path.casefold() for other in self.docs):
                    raise ValueError("文档名不能仅大小写不同")
            note += length_note(name, text, summary=summary)
        except ValueError as exc:
            return ToolResult.error(f"{name} 本次修改未生效：{exc}")
        self.docs[path] = text
        if summary:
            self.summary_staged = True
        count = f"替换 {len(edits)} 处，" if action == "edit" else ""
        return (f"已暂存 {name}，{count}{character_count(original or '')} → {character_count(text)} 字符。"
                + note)

    def finish(self, summary=None):
        if self.version:
            return ToolResult.error("同一批次只能提交一次")
        if summary is None and not self.summary_staged:
            return ToolResult.error("本次尚未暂存主摘要，请传入完整 summary")
        docs = self.docs.copy()
        if summary is not None:
            docs["summary.md"] = summary.strip()
        try:
            version, warnings = self.files.snapshot(docs)
        except ValueError as exc:
            return ToolResult.error(f"尚未提交：{exc}")
        self.docs = docs
        self.summary_staged = True
        self.version = version
        self.warnings = warnings
        return "\n".join(["交接校验通过。", *warnings])

    def stats(self):
        old, new = self.original.keys() - {"summary.md"}, self.docs.keys() - {"summary.md"}
        changed = sum(self.original[path] != self.docs[path] for path in old & new)
        return f"附录新增 {len(new - old)}、修改 {changed}、删除 {len(old - new)}"
