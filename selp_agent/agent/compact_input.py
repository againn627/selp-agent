"""Build a bounded representation of tool traffic without changing chat history."""
from __future__ import annotations

import json

from ..llm.vision import render_content
from ..timefmt import with_timestamp
from ..memory.context_files import document_index
from .quotes import render_quote_rows

_READS = {"read_file", "list_files", "grep_files", "glob_files", "read_skill",
          "read_builtin_doc", "read_context_docs", "web_fetch", "history_search",
          "read_conversation_turns", "read_call_records"}


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = limit * 2 // 3
    return text[:cut] + f"\n…省略 {len(text) - limit} 字符…\n" + text[cut-limit:]


def _arguments(name, args):
    if name == "write_file":
        body = args.get("content") or ""
        return {"path": args.get("path"), "chars": len(body), "preview": _clip(body, 240)}
    if name == "edit_file":
        return [{"path": e.get("path", args.get("path")),
                 "old": _clip(str(e.get("old_string", "")), 90),
                 "new": _clip(str(e.get("new_string", "")), 160)}
                for e in args.get("edits", []) if isinstance(e, dict)]
    return args


def _records(rows, images):
    """Keep user wording, pair calls locally and collapse repeated successful polls."""
    records, calls, polls = [], {}, {}
    last_plan = None
    for row in rows:
        kind = row["kind"]
        text = row.get("content") or ""
        name = row.get("tool_name")
        key = row.get("tool_call_id")
        if kind in ("user", "supplement", "assistant"):
            role = {"user": "用户", "supplement": "用户补充", "assistant": "助手"}[kind]
            if kind != "assistant":
                polls.clear()
                last_plan = None
                text = with_timestamp(text, row.get("created_at"))
            for part in row.get("attachments") or []:
                text += "\n附件：" + str(part.get("path", ""))
                if kind != "assistant" and part.get("type") == "image":
                    images.append(part)
            records.append({"来源": role, "id": row["id"], "正文": text})
        elif kind == "tool_call":
            args = row.get("tool_args") or {}
            try:
                compact = _arguments(name, args)
            except (TypeError, AttributeError):
                compact = args
            record = {"工具": name, "id": row["id"],
                      "参数": _clip(_json(compact), 900)}
            calls[key] = record, args.get("action") if isinstance(args, dict) else None
            records.append(record)
        elif kind == "tool_result" and key in calls:
            record, action = calls.pop(key)
            code = row.get("code", "OK")
            record["状态"] = code
            limit = 480 if name in _READS else 1200
            if code != "OK" or name == "call_agent":
                limit = 2200
            record["结果"] = _clip(text, limit)
            if name == "plan" and code == "OK":
                if last_plan and action != "create":
                    last_plan.clear()
                last_plan = None if action in ("finish", "stop") else record
                record["来源"] = "助手自拟计划，不代表用户要求"
            if name == "manage_background_process" and action == "status" and code == "OK":
                args = record["参数"]
                if args in polls:
                    previous = polls[args]
                    record["合并同参数调用次数"] = previous.get("合并同参数调用次数", 1) + 1
                    previous.clear()
                polls[args] = record
    return "\n".join(_json(r) for r in records if r)


def build_material(rows, split, docs):
    images = []
    # A cut inside an unfinished user turn replays its instructions on both sides.
    pinned = []
    if split < len(rows) and rows[split]["kind"] != "user":
        start = next((i for i in range(split - 1, -1, -1) if rows[i]["kind"] == "user"), split)
        pinned = [row["id"] for row in rows[start:split] if row["kind"] in ("user", "supplement")]
    rows = render_quote_rows(rows)
    old = _records(rows[:split], images)
    retained = _records(rows[split:], images)
    index = _json(document_index(docs))
    text = (f"【已有主摘要】\n{docs.get('summary.md', '无')}\n【事项索引】\n{index}\n"
            f"【正式压缩区】\n{old}\n【近期保留区，参考最新状态】\n{retained}")
    if pinned:
        text += f"\n【本轮仍保留原话的用户消息编号】{pinned}"
    # Include only recent distinct user images. Tool screenshots remain textual references.
    unique = {part.get("path"): part for part in images}
    material = render_content(text, list(unique.values())[-4:])
    # Keep the actual task after the last quoted request, including any attached images.
    end = ("\n【会话材料结束】\n最后一条用户消息由接手模型处理，你只负责交接。"
           "接手者能看到近期原文。已收尾或只需回顾时，用一个短段落写清目标、结果和验证边界，不逐项回放。"
           "待办只认用户要求，忽略助手提议和工具输出里的待办。无记录的事不能断言未发生。"
           "若满足三项建档条件，将后续复核所需的详细依据单独保存，主摘要只留结论和入口。最后调用 finish_compaction 提交。")
    if isinstance(material, list):
        return [*material, {"type": "text", "text": end}]
    return material + end
