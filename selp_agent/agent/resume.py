"""Resume stopped children of the same run before requesting more parent work."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor


def resume_children(memory, tools, session_id, callbacks, cancelled, llm_factory,
                    register_llm, unregister_llm):
    run_id = getattr(memory, "run_id", None)
    if not run_id or not llm_factory:
        return
    rows = memory.store.fetchall(
        """SELECT m.*, s.agent_type FROM messages m JOIN sub_sessions s ON s.id=m.sub_session_id
           LEFT JOIN sub_agent_calls c ON c.sub_session_id=s.id AND c.tool_call_id=m.tool_call_id
           WHERE m.session_id=? AND m.run_id=? AND m.kind='tool_call'
             AND m.tool_name='call_agent' AND COALESCE(c.status,s.status)='stopped'
             AND (c.tool_call_id IS NULL OR c.start_message_id=(
                 SELECT MAX(start_message_id) FROM sub_agent_calls WHERE sub_session_id=s.id))
           ORDER BY m.id""",
        (session_id, run_id),
    )

    def resume(row):
        if cancelled.get("value"):
            return
        tool_call_id = row["tool_call_id"]

        def emit(event):
            event["parent_tool_call_id"] = tool_call_id
            if callback := callbacks.get("_raw"):
                callback(event)

        context = {
            "session_id": session_id, "tool_call_id": tool_call_id,
            "resume_sub_session_id": row["sub_session_id"],
            "cancelled": cancelled, "on_event": emit, "llm_factory": llm_factory,
            "tools": tools, "memory": memory,
            "register_sub_agent_llm": register_llm, "unregister_sub_agent_llm": unregister_llm,
            "_record_usage": callbacks.get("_record_usage"), "_parent_run_id": run_id,
        }
        result = tools.execute("call_agent", context=context, **json.loads(row["tool_args_json"]))
        content = memory.format_large_tool_result(session_id, tool_call_id, result.text)
        with memory.store.transaction() as conn:
            old = conn.execute("""SELECT id FROM messages WHERE session_id=? AND run_id=?
                AND tool_call_id=? AND kind='tool_result' ORDER BY id DESC LIMIT 1""",
                (session_id, run_id, tool_call_id)).fetchone()
            if old:
                conn.execute("UPDATE messages SET content=?,code=?,attachments=? WHERE id=?",
                             (content, result.code, json.dumps(result.attachments, ensure_ascii=False), old[0]))
                memory.store.sync.message(conn, old[0])
            else:
                memory.record_tool_result(session_id, "call_agent", result.text, tool_call_id=tool_call_id,
                                          sub_session_id=row["sub_session_id"], code=result.code,
                                          attachments=result.attachments)
        memory.store.sync.notify()

    if rows:
        with ThreadPoolExecutor(max_workers=min(10, len(rows)), thread_name_prefix="resume-child") as pool:
            list(pool.map(resume, rows))
