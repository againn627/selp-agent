"""Independent, bounded handoff requests with a per-file draft."""
from __future__ import annotations

import time
from pathlib import Path

from ..config import INTRA_TURN_THRESHOLD
from ..logging_utils import get_logger
from ..tools.context_docs import Draft
from .compact_input import build_material

MAX_REQUESTS = 50
# Keyed by the number of completed rounds with at least one successful tool.
REMINDERS = {
    5: "请优先完成必要的交接资料，尽快提交主摘要，不再扩展范围。",
    9: "请确保主摘要已经形成，优先解决影响交接的问题，省略非必要的重整和检查，尽快提交。",
}
PROMPT = Path(__file__).with_name("prompts").joinpath("compaction.md").read_text(encoding="utf-8")
logger = get_logger(__name__)


class HandoffMemory:
    def __init__(self, parent, cid):
        self.store = parent.store
        self.project_context = getattr(parent, "project_context", None)
        self.parent_session_id = getattr(parent, "parent_session_id", "")
        self.cid = cid
        self.failed = False
        self.succeeded = False

    def record_assistant_message(self, sid, text, **kwargs):
        return self.store.compactions.add_message(self.cid, "assistant", "assistant", text)

    def record_thinking(self, sid, text):
        return self.store.compactions.add_message(self.cid, "assistant", "thinking", text)

    def record_tool_call(self, sid, name, args, tool_call_id=None):
        return self.store.compactions.add_message(self.cid, "assistant", "tool_call", "", tool_name=name, tool_args=args, tool_call_id=tool_call_id)

    def record_tool_result(self, sid, name, result, **kwargs):
        if kwargs.get("code") == "OK":
            self.succeeded = True
        else:
            self.failed = True
        return self.store.compactions.add_message(self.cid, "tool", "tool_result", result, tool_name=name, **kwargs)

    def format_large_tool_result(self, sid, tcid, result):
        return result


def run_handoff(memory, session_id, rows, split, llm, cancelled, trigger=None):
    from .loop import _execute_turn, _StopLoop, _OutputLimit

    store = memory.store.compactions
    child = session_id if getattr(memory, "parent_session_id", "") else None
    root = memory.parent_session_id if child else session_id
    # Both boundaries refer to the same frozen input. Later supplements belong to the next request.
    boundary, anchor = rows[split - 1]["id"], rows[-1]["id"]
    active = store.active(root, child)
    previous = active["source_until_message_id"] if active else 0
    first = next((r["id"] for r in rows[:split] if r["id"] > previous), None)
    if first is None:
        return None
    started = time.time()
    tokens = {"prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0}
    cid = store.begin(root, child, first, boundary, anchor, getattr(llm, "model", ""),
                      memory.run_id, getattr(memory, "parent_tool_call_id", None),
                      base_id=active["id"] if active else None)

    def notice(text):
        store.add_message(cid, "system", "notice", text)

    def on_usage(info):
        for key in tokens:
            tokens[key] += info.get(key) or 0
        memory.store.usage.record(
            run_id=memory.run_id, session_id=root, project_id=memory.project_id, provider_id=None,
            model_id=getattr(llm, "model", None), started_at=started, scene="compact", owner_key=cid,
            prompt_tokens=info["prompt_tokens"], completion_tokens=info.get("completion_tokens") or 0,
            cached_tokens=info.get("cached_tokens"), extra={"sub_session_id": child})

    try:
        draft = Draft(store.files, active["context_version_hash"] if active else None)
        messages = [{"role": "system", "content": PROMPT},
                    {"role": "user", "content": build_material(rows, split, draft.docs)}]

        def feedback(text):
            messages.append({"role": "user", "content": text})
            store.add_message(cid, "user", "notice", text)

        trace = HandoffMemory(memory, cid)
        store.add_message(cid, "system", "instruction", PROMPT)
        before = max(trigger.values()) if trigger else None
        notice(f"历史阈值 {memory.compact_threshold}，轮内阈值 {INTRA_TURN_THRESHOLD}，保留目标 {memory.keep_tokens} tokens。"
               f"压缩前 {before or '未知'}，整理材料估算 {memory._estimate_prompt_tokens(messages)} tokens。"
               f"原文移出至 message_id={boundary}，参考至 message_id={anchor}。")
        effective = 0
        for number in range(1, MAX_REQUESTS + 1):
            if cancelled.get("value"):
                break
            if number == MAX_REQUESTS - 1:
                messages.append({"role": "user", "content": "含本轮仅余两次请求。请完成必要修正，下一轮只能提交。"})
            elif number == MAX_REQUESTS:
                messages.append({"role": "user", "content": "最后一次请求，仅可调用 finish_compaction 提交。请确保主摘要自洽、链接有效。"})
            trace.failed = trace.succeeded = False
            tools = draft.tools(final_only=number == MAX_REQUESTS)
            try:
                _execute_turn(llm, tools, trace, session_id, messages, {"usage_detail": on_usage},
                              cancelled, logger, is_sub_agent=True)
            except (_StopLoop, _OutputLimit) as exc:
                hint = ("输出超限，请精简后重新提交。" if isinstance(exc, _OutputLimit)
                        else "尚未提交。请勿回答历史消息，先整理必要的附录，再用 finish_compaction 提交主摘要。")
                feedback(hint)
                continue
            if cancelled.get("value"):
                break
            if trace.failed and draft.version:
                draft.version = None
                feedback("同批有操作失败，尚未提交。已保留成功项和摘要草稿。仅修正失败项，核对后再提交。")
            if draft.version:
                for warning in draft.warnings:
                    notice(warning)
                size = len(store.files.summary(draft.version))
                notice(f"请求 {number} 次，摘要 {size} 字符，{draft.stats()}。"
                       f"累计输入 {tokens['prompt_tokens']}，其中缓存 {tokens['cached_tokens']}，"
                       f"输出 {tokens['completion_tokens']} tokens。")
                store.finish(cid, "completed", draft.version)
                return cid
            if trace.succeeded:
                effective += 1
                if effective in REMINDERS and number < MAX_REQUESTS - 2:
                    messages.append({"role": "user", "content": REMINDERS[effective]})
        if not cancelled.get("value"):
            raise RuntimeError(f"上下文整理已达 {MAX_REQUESTS} 次请求，未能提交，原快照保留")
    except Exception as exc:
        if not cancelled.get("value"):
            store.finish(cid, "failed", error=str(exc))
            raise
    store.finish(cid, "stopped", error="交接被停止")
    return None
