"""消息读取 API。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from .._backend_ref import get_backend
from ..global_events import bus as events
from ..memory.session_store import TOOL_RESULT_PREVIEW_CHARS, TURN_PAGE_MAX_MESSAGES, TURN_PAGE_TURNS
from ..memory.sub_manager import SubMemory


router = APIRouter()
RETRYABLE_TOOLS = {
    "read_file",
    "read_image",
    "list_files",
    "glob_files",
    "grep_files",
    "web_fetch",
    "read_memory",
    "read_skill",
    "read_builtin_doc",
    "read_context_docs",
    "call_agent",
}


@router.get("/api/sessions/{session_id}/changes")
def list_changes(session_id: str) -> dict:
    backend = get_backend()
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    return {"changes": backend.store.changes.list(session_id)}


@router.get("/api/sessions/{session_id}/changes/{run_id}")
def get_changes(session_id: str, run_id: str) -> dict:
    changes = get_backend().store.changes.get(session_id, run_id)
    if changes is None:
        raise HTTPException(404, "变更记录不存在")
    return changes


def _enrich_sub_agent(messages: list[dict], sub_memory: SubMemory) -> None:
    for item in messages:
        sub_id = item.get("sub_session_id")
        if not sub_id or item.get("kind") != "tool_call":
            continue
        info = sub_memory.call_info(sub_id, item.get("tool_call_id", ""))
        item["sub_agent_status"] = info["status"]
        item["sub_agent_type"] = info["agent_type"]
        item["sub_agent_name"] = info["name"]
        # Snapshots and live mutations carry the same canonical child messages.
        # Tool-call/result presentation is handled by each platform's view adapter.
        item["sub_agent_after_id"] = info["start_message_id"]
        item["sub_agent_until_id"] = info["end_message_id"]
        item["sub_agent_messages"] = sub_memory.get_messages_since(
            sub_id, info["start_message_id"], result_preview=TOOL_RESULT_PREVIEW_CHARS,
            until_message_id=info["end_message_id"],
        )


@router.get("/api/sessions/{session_id}/compactions/{compaction_id}")
def get_compaction(session_id: str, compaction_id: str) -> dict:
    b = get_backend()
    row = b.store.fetchone("SELECT * FROM context_compactions WHERE id=? AND session_id=?", (compaction_id,session_id))
    if not row:
        raise HTTPException(404, "交接记录不存在")
    documents = []
    if row["status"] == "completed" and row["context_version_hash"]:
        files = b.store.compactions.files
        try:
            documents = [{"path": path, "content": files.get(digest).decode("utf-8")}
                         for path, digest in sorted(files.manifest(row["context_version_hash"]).items())]
        except (OSError, ValueError, UnicodeError) as exc:
            raise HTTPException(500, "交接资料读取失败") from exc
    usage = b.store.fetchone(
        """SELECT request_count, prompt_tokens, cached_tokens, completion_tokens
           FROM usage_records WHERE scene='compact' AND owner_key=? AND session_id=?""",
        (compaction_id, session_id),
    )
    return {
        "compaction": b.store.compactions.describe(row),
        "messages": b.store.compactions.messages(compaction_id),
        "documents": documents,
        "usage": dict(usage) if usage else None,
    }


@router.get("/api/sessions/{session_id}/turns")
def get_turns(session_id: str) -> dict:
    b = get_backend()
    return {"session_id": session_id, "turns": b.store.sessions.get_user_turns(session_id)}


@router.get("/api/sessions/{session_id}/runs")
def get_runs(session_id: str) -> dict:
    """会话下所有 run 的权威终态（来自 runs 表，重启后仍在）。

    供前端在只刷新会话列表、尚未拉消息时也能判断该会话是否有活跃任务。
    """
    b = get_backend()
    if not b.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    return {"session_id": session_id, "runs": b.store.sessions.get_runs(session_id)}


@router.get("/api/sessions/{session_id}/messages")
def get_messages(
    session_id: str,
    turns: int = Query(TURN_PAGE_TURNS, ge=1, le=20),
    limit: int = Query(TURN_PAGE_MAX_MESSAGES, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
    after_id: int | None = Query(None, ge=0),
) -> dict:
    b = get_backend()
    # after_id 给定即走正向增量：只返回 id > after_id 的新消息，供前端尾部追加、不整屏刷新。
    # 它与 before_id 的按轮翻页语义互斥，优先处理。
    if after_id is not None:
        messages = b.store.sessions.get_messages_after(session_id, after_id, limit)
        if messages:
            _enrich_sub_agent(messages, SubMemory(b.store))
        return {
            "session_id": session_id,
            "messages": messages,
            "has_more": len(messages) >= limit,
            # 权威 run 终态随消息一起返回：前端按 run 状态渲染轮次，
            # 拉一次消息即可得到一致状态，无需额外请求、不引入轮询。
            "runs": b.store.sessions.get_runs(session_id),
            "compactions": b.store.compactions.list(session_id),
        }
    messages, has_more = b.store.sessions.get_messages_page(
        session_id=session_id,
        turns=turns,
        max_messages=limit,
        before_message_id=before_id,
    )
    tool_calls = {
        message.get("tool_call_id"): message
        for message in messages
        if message.get("kind") == "tool_call" and message.get("tool_call_id")
    }
    for message in messages:
        sub_session_id = message.get("sub_session_id")
        if sub_session_id and message.get("kind") == "tool_result":
            call = tool_calls.get(message.get("tool_call_id"))
            if call is not None:
                call["sub_session_id"] = sub_session_id
                # 工具调用气泡显示的是结果正文：完整字符数挂到调用上，前端用它提示被截断。
                if message.get("content_chars"):
                    call["tool_result_chars"] = message["content_chars"]
    _enrich_sub_agent(messages, SubMemory(b.store))
    return {
        "session_id": session_id,
        "messages": messages,
        "has_more": has_more,
        "runs": b.store.sessions.get_runs(session_id),
        "compactions": b.store.compactions.list(session_id),
    }


@router.post("/api/sessions/{session_id}/messages/{message_id}/rewind")
def rewind_message(session_id: str, message_id: int) -> dict[str, str]:
    backend = get_backend()
    if backend.run_manager.is_running(session_id):
        raise HTTPException(409, "任务运行中，不能重新编辑")
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    try:
        text = backend.store.sessions.rewind_latest_user_message(
            session_id,
            message_id,
            RETRYABLE_TOOLS,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    events.publish("message.rewound", session_id=session_id)
    return {"status": "ok", "text": text}
