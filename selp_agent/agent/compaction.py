"""One text-only request per checkpoint, with atomic publication on success."""
from __future__ import annotations

import time
from pathlib import Path

from .compact_input import build_material

PROMPT = Path(__file__).with_name("prompts").joinpath("compaction.md").read_text(encoding="utf-8")


def run_handoff(memory, session_id, rows, split, llm, cancelled, trigger=None):
    store = memory.store.compactions
    child = session_id if getattr(memory, "parent_session_id", "") else None
    root = memory.parent_session_id if child else session_id
    # Both boundaries refer to the same frozen input. Later supplements belong to the next request.
    boundary, anchor = rows[split - 1]["id"], rows[-1]["id"]
    active = store.active(root, child)
    previous = active["source_until_message_id"] if active else 0
    # A previous mid-turn cut may have pinned inputs already covered by the summary.
    outgoing = [row for row in rows[:split] if row["id"] > previous]
    if not outgoing:
        return None
    started = time.time()
    cid = store.begin(root, child, outgoing[0]["id"], boundary, anchor, getattr(llm, "model", ""),
                      memory.run_id, getattr(memory, "parent_tool_call_id", None),
                      base_id=active["id"] if active else None, before_tokens=max(trigger.values()) if trigger else None)

    def on_usage(info):
        memory.store.usage.record(
            run_id=memory.run_id, session_id=root, project_id=memory.project_id, provider_id=None,
            model_id=getattr(llm, "model", None), started_at=started, scene="compact", owner_key=cid,
            prompt_tokens=info["prompt_tokens"], completion_tokens=info.get("completion_tokens") or 0,
            cached_tokens=info.get("cached_tokens"), extra={"sub_session_id": child})

    try:
        material = build_material(memory._clear_old_tool_results(outgoing),
                                  active["summary_text"] if active else "")
        messages = [{"role": "system", "content": PROMPT}, {"role": "user", "content": material}]
        chunks = []
        finished = False
        if not cancelled.get("value"):
            memory.ensure_fits_window(llm, messages, tools=False)
            for event in llm.chat(messages=messages, tools=None):
                if cancelled.get("value"):
                    break
                if event["type"] == "text_delta":
                    chunks.append(event["text"])
                elif event["type"] == "usage" and event.get("prompt_tokens"):
                    on_usage(event)
                elif event["type"] == "finish":
                    finished = event["reason"] == "stop" and not event.get("tool_calls")
        if not cancelled.get("value"):
            summary = "".join(chunks).strip()
            if not finished or not summary:
                raise RuntimeError("未收到完整交接摘要，已保留原上下文")
            # The unfinished turn's user and supplements are replayed with the live tail.
            replay_end = boundary
            if split < len(rows) and rows[split]["kind"] != "user":
                replay_end = next((r["id"] - 1 for r in reversed(rows[:split]) if r["kind"] == "user"), boundary)
            users = memory._historical_users(session_id, replay_end)
            if not cancelled.get("value"):
                store.finish(cid, "completed", summary=summary, user_messages=users)
                return cid
    except Exception as exc:
        if not cancelled.get("value"):
            store.finish(cid, "failed", error=str(exc))
            raise
    store.finish(cid, "stopped", error="交接被停止")
    return None
