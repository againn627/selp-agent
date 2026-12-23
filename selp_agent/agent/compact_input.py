"""Build a bounded representation of tool traffic without changing chat history."""
from __future__ import annotations

import json

from ..timefmt import with_timestamp
from .quotes import render_quote_rows

_READS = {"read_file", "list_files", "grep_files", "glob_files", "read_skill",
          "read_builtin_doc", "web_fetch", "history_search",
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


def _records(rows):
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


def build_material(rows, summary: str) -> str:
    """Only the outgoing prefix may affect what we report about the past."""
    size = len(summary.replace("\r\n", "\n"))
    guidance = f"上一份摘要共 {size} 字符。"
    if size > 12000:
        guidance += ("已超过 12000 字符建议上限，本次必须重点缩减历史内容。"
                     "合并旧事项，去掉重复过程和已失效结论，保留未完成工作与必要线索，目标 9000 字符以内。")
    elif size > 9000:
        guidance += "篇幅偏长，合并本次进展时主动精简较早事项，尽量控制在 9000 字符以内。"
    records = _records(render_quote_rows(rows))
    return (f"{guidance}\n【上次交接摘要】\n{summary or '无'}\n"
            f"【本次移出的对话记录】\n{records}\n【记录结束】\n只输出更新后的完整 Markdown 交接摘要。")
