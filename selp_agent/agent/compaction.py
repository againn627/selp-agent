"""Run a temporary handoff against a copy of the agent prefix, auto-commit on final reply."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import time

from ..logging_utils import get_logger
from ..tools.base import ToolRegistry, ToolResult
from ..tools.file import register_file_tools
from ..tools.history import register_history_tools
from ..tools.search import register_search_tools


class HandoffMemory:
    def __init__(self, parent, cid):
        self.store = parent.store
        self.project_context = getattr(parent, "project_context", None)
        self.parent_session_id = getattr(parent, "parent_session_id", "")
        self.cid = cid

    def record_assistant_message(self, sid, text, **kwargs):
        return self.store.compactions.add_message(self.cid, "assistant", "assistant", text)

    def record_thinking(self, sid, text):
        return self.store.compactions.add_message(self.cid, "assistant", "thinking", text)

    def record_tool_call(self, sid, name, args, tool_call_id=None):
        return self.store.compactions.add_message(self.cid, "assistant", "tool_call", "", tool_name=name, tool_args=args, tool_call_id=tool_call_id)

    def record_tool_result(self, sid, name, result, **kwargs):
        return self.store.compactions.add_message(self.cid, "tool", "tool_result", result, tool_name=name, **kwargs)

    def format_large_tool_result(self, sid, tcid, result):
        return result


class HandoffTools(ToolRegistry):
    """Expose only handoff tools and restrict writes to this owner's Markdown."""
    READ_TOOLS = {"read_file", "read_image", "list_files", "glob_files", "grep_files", "history_search", "read_conversation_turns", "read_call_records"}
    WRITE_TOOLS = {"write_file", "edit_file", "delete_file"}

    def __init__(self, source, memory, owner, boundary, directory):
        super().__init__()
        allowed = self.READ_TOOLS | self.WRITE_TOOLS
        self._tools = {name: tool for name, tool in source._tools.items() if name in allowed} if source else {}
        file_tools = ToolRegistry()
        register_file_tools(file_tools)
        register_search_tools(file_tools)
        register_history_tools(file_tools, memory)
        for name, tool in file_tools._tools.items():
            self._tools.setdefault(name, tool)
        self.memory, self.owner, self.boundary, self.directory = memory, owner, boundary, directory.resolve()

    def _path(self, value):
        p = Path(value).expanduser()
        return (p if p.is_absolute() else self.directory / p).resolve()

    def execute(self, name, /, context=None, **kwargs):
        context = {**(context or {}), "context_root": str(self.directory), "history_until_message_id": self.boundary}
        if name in self.WRITE_TOOLS:
            try:
                if name == "edit_file":
                    edits = [{**e, "path": str(self._path(e.get("path") or kwargs.get("path", "")))} for e in kwargs.get("edits", [])]
                    kwargs = {**kwargs, "edits": edits}
                    if "path" in kwargs:
                        kwargs["path"] = str(self._path(kwargs["path"]))
                    paths = [Path(e["path"]) for e in edits]
                else:
                    kwargs = {**kwargs, "path": str(self._path(kwargs.get("path", "")))}
                    paths = [Path(kwargs["path"])]
                if not paths or any(not p.is_relative_to(self.directory) or p.suffix.lower() != ".md" for p in paths):
                    return ToolResult.error("交接时只能修改本会话交接目录中的 Markdown 文件")
                return super().execute(name, context=context, **kwargs)
            except (ValueError, OSError, KeyError) as exc:
                return ToolResult.error(str(exc), "INVALID_ARGUMENT")
        if name not in self.READ_TOOLS:
            return ToolResult.error("内部交接只允许读取资料与维护本会话交接文件，不执行业务工具")
        if name in {"read_file", "list_files"} and "path" in kwargs and not Path(kwargs["path"]).is_absolute():
            kwargs["path"] = str(self._path(kwargs["path"]))
        if self.owner and name in {"history_search", "read_conversation_turns", "read_call_records"} and kwargs.get("session") in (None, "", "this", self.owner):
            return self._read_child(name, kwargs)
        return super().execute(name, context=context, **kwargs)

    def _read_child(self, name, args):
        rows = self.memory.get_messages_since(self.owner, until_message_id=self.boundary)
        if name == "history_search":
            terms = args.get("query", "").lower().split()
            hits, anchor = [], 0
            for row in rows:
                if row["kind"] == "user":
                    anchor = row["id"]
                if row["kind"] == "thinking":
                    continue
                if not args.get("include_tools") and row["kind"] not in {"user", "assistant", "supplement", "error"}:
                    continue
                text = (row.get("content") or "")
                if row["kind"] == "tool_call":
                    text = (row.get("tool_name") or "") + " " + json.dumps(row.get("tool_args") or {}, ensure_ascii=False)
                if terms and not any(term in text.lower() for term in terms):
                    continue
                hits.append({"message_id":row["id"], "anchor_message_id":anchor, "kind":row["kind"],
                             "tool_name":row.get("tool_name"), "snippet":text[:300]})
            start, size = max(0,int(args.get("offset",0))), max(1,min(int(args.get("limit",10)),10))
            return ToolResult(json.dumps({"session_id":self.owner,"hits":hits[start:start+size],"total":len(hits),
                "next_offset":start+size if start+size<len(hits) else None},ensure_ascii=False))
        if name == "read_call_records":
            wanted = {int(i) for i in args.get("ids",[])}
            selected = [r for r in rows if r["id"] in wanted and r["kind"] in {"tool_call","tool_result"}]
            if not selected or {r["id"] for r in selected} != wanted:
                return ToolResult.error("请传本次交接边界内的有效工具消息 ID")
            call_ids = {r.get("tool_call_id") for r in selected}
            part = args.get("part","both")
            selected = [r for r in rows if r.get("tool_call_id") in call_ids and r.get("tool_call_id")
                        and (part=="both" or r["kind"]==("tool_call" if part=="args" else "tool_result"))]
            body = json.dumps(selected,ensure_ascii=False)
            offset, limit = max(0,int(args.get("offset",0))), max(1,min(int(args.get("max_chars",4000)),20000))
            return ToolResult(json.dumps({"session_id":self.owner,"content":body[offset:offset+limit],
                "next_offset":offset+limit if offset+limit<len(body) else None},ensure_ascii=False))
        anchor = int(args.get("anchor_message_id",0))
        count = max(1,min(int(args.get("count",3)),5))
        starts = [i for i,r in enumerate(rows) if r["kind"]=="user"]
        if not starts:
            return ToolResult(json.dumps({"session_id":self.owner,"messages":[]}))
        position = next((n for n,i in reversed(list(enumerate(starts))) if rows[i]["id"]<=anchor),max(0,len(starts)-count))
        if args.get("direction")=="backward":
            position, end = max(0,position-count+1), position+1
        else:
            end = position+count
        rows = rows[starts[position]:starts[end] if end<len(starts) else len(rows)]
        full = args.get("mode")=="full"
        visible = []
        for row in rows:
            if row["kind"]=="thinking" or not full and row["kind"] not in {"user","assistant","supplement","error"}:
                continue
            item = {key:row.get(key) for key in ("id","role","kind","tool_name","tool_call_id","code")}
            body = row.get("content") or ""
            item["content"] = body[:2000] if row["kind"]=="tool_result" else body
            arguments = json.dumps(row.get("tool_args") or {},ensure_ascii=False)
            if row["kind"]=="tool_call":
                item["arguments"] = arguments[:2000]
            if len(body)>2000 and row["kind"]=="tool_result" or row["kind"]=="tool_call" and len(arguments)>2000:
                item["read_with"] = {"tool":"read_call_records","session":"this","ids":[row["id"]]}
            visible.append(item)
        return ToolResult(json.dumps({"session_id":self.owner,"messages":visible,
            "hint":"工具详情需要时用 read_call_records 分页读取"},ensure_ascii=False))


def build_handoff_request(session_id, directory):
    template = Path(__file__).with_name("prompts").joinpath("compaction.md").read_text(encoding="utf-8").strip()
    files = sorted((path.relative_to(directory).as_posix() for path in directory.rglob("*")
                    if path.is_file() and not path.is_symlink() and path.suffix.lower() == ".md"),
                   key=lambda name: (name != "summary.md", name))
    listing = "\n".join(f"- {name}" for name in files) if files else "- 暂无 Markdown 文件。"
    if "summary.md" not in files:
        listing += "\n- summary.md 尚不存在，需要创建。"
    if not any(name.startswith("documents/") for name in files):
        listing += "\n- documents/ 下暂无 Markdown 附录文件。"
    return (template + f"\n\n## 本次交接资料\n"
            f"- 来源会话：{session_id}\n"
            f"- 资料目录：{directory}\n"
            f"- 摘要文件：{directory / 'summary.md'}\n\n"
            f"### 当前交接文件完整清单（相对于资料目录）\n{listing}\n")


def run_handoff(memory, session_id, candidates, llm, prefix, cancelled, trigger=None):
    from .loop import _execute_turn, _StopLoop, _OutputLimit
    store = memory.store.compactions
    child = session_id if getattr(memory, "parent_session_id", "") else None
    root = memory.parent_session_id if child else session_id
    boundary = candidates[-1]["id"]
    recent = memory.get_messages_since(session_id) if child else memory.store.sessions.get_messages_since(session_id)
    anchor = recent[-1]["id"]
    cid = store.begin(root,child,candidates[0]["id"],boundary,anchor,getattr(llm,"model",""),
                      getattr(memory,"run_id",None),getattr(memory,"parent_tool_call_id",None))
    try:
        directory = store.files.directory(root, child)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "documents").mkdir(exist_ok=True)
        active = store.active(root, child)
        if active and not (directory / "summary.md").exists():
            store.files.restore(active["context_version_hash"], directory)
        prompt = build_handoff_request(session_id, directory)
        trace = HandoffMemory(memory, cid)
        tools = HandoffTools(getattr(memory,"tool_registry",None),memory,child,boundary,directory)
        messages = copy.deepcopy(prefix)
        messages.append({"role":"user","content":prompt})
        store.add_message(cid,"system","notice",f"压缩配置：触发阈值 {memory.compact_threshold} tokens，原文保留量 {memory.keep_tokens} tokens。")
        if trigger is not None:
            store.add_message(cid,"system","notice",
                f"正常阈值触发：上下文估算 {trigger['estimated']} tokens，最近请求用量 {trigger['actual']} tokens；"
                f"两者取大值，超过配置阈值 {memory.compact_threshold} tokens。")
        else:
            store.add_message(cid,"system","notice","直接发起整理，未经过上下文阈值判断。")
        store.add_message(cid,"user","instruction",prompt)
        usage = memory.store.usage
        def on_usage(info):
            usage.record(run_id=getattr(memory,"run_id",None),session_id=root,project_id=getattr(memory,"project_id",None),
                         provider_id=None,model_id=getattr(llm,"model",None),started_at=time.time(),scene="compact",owner_key=cid,
                         prompt_tokens=info.get("prompt_tokens") or 0,completion_tokens=info.get("completion_tokens") or 0,
                         cached_tokens=info.get("cached_tokens"),extra={"sub_session_id":child})
        callbacks = {"usage_detail":on_usage}
        while not cancelled.get("value"):
            try:
                _execute_turn(llm,tools,trace,session_id,messages,callbacks,cancelled,get_logger(__name__),is_sub_agent=True)
            except _StopLoop as done:
                if cancelled.get("value"):
                    break
                messages.append({"role":"assistant","content":done.text})
                try:
                    version,warnings = store.files.snapshot(directory)
                except (ValueError, OSError, UnicodeError) as exc:
                    notice = f"交接检查未通过：{exc}。请继续使用文件工具修正，完成后再回复。"
                    store.add_message(cid,"user","notice",notice)
                    messages.append({"role":"user","content":notice})
                    continue
                if cancelled.get("value"):
                    break
                if warnings:
                    store.add_message(cid,"system","notice","\n".join(warnings))
                store.finish(cid,"completed",version)
                return True
            except _OutputLimit:
                notice = "本次输出超限，请分批使用文件工具整理，完成后简短回复。"
                store.add_message(cid,"user","notice",notice)
                messages.append({"role":"user","content":notice})
        store.finish(cid,"stopped",error="交接被停止")
        return False
    except Exception as exc:
        row = memory.store.fetchone("SELECT status FROM context_compactions WHERE id=?", (cid,))
        if row and row["status"] == "running":
            store.add_message(cid,"system","error",str(exc))
            store.finish(cid,"stopped" if cancelled.get("value") else "failed",error=str(exc))
        raise
