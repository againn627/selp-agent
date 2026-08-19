"""会话管理 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .._backend_ref import get_backend


router = APIRouter()

DEFAULT_SESSION_TITLES = {"默认会话", "新会话", ""}
TITLE_GENERATION_THRESHOLD = 10
TITLE_MAX_CHARS = 20
TITLE_INPUT_MAX_CHARS = 2000


class CreateSessionReq(BaseModel):
    title: str = "新会话"


class PatchSessionReq(BaseModel):
    title: str | None = None


class GenerateTitleReq(BaseModel):
    text: str


def _normalize_title_text(text: str) -> str:
    return " ".join(text.strip().split())


def _clean_generated_title(text: str, fallback: str) -> str:
    title = _normalize_title_text(text)
    for prefix in ("标题：", "标题:"):
        if title.startswith(prefix):
            title = title[len(prefix):].strip()
    title = title.strip("\"'“”‘’《》〈〉【】")
    title = title.rstrip("。！？.!?；;：:")
    title = title or fallback
    if len(title) <= TITLE_MAX_CHARS:
        return title
    cutoff = TITLE_MAX_CHARS - 1
    prefix = title[:cutoff].rstrip()
    if (
        prefix
        and cutoff < len(title)
        and prefix[-1].isascii()
        and prefix[-1].isalnum()
        and title[cutoff].isascii()
        and title[cutoff].isalnum()
    ):
        word_start = len(prefix)
        while word_start > 0 and prefix[word_start - 1].isascii() and prefix[word_start - 1].isalnum():
            word_start -= 1
        if word_start > 0:
            prefix = prefix[:word_start].rstrip()
    return f"{prefix}…"


@router.get("/api/sessions")
def list_sessions(limit: int = 10) -> dict[str, Any]:
    b = get_backend()
    return {
        "sessions": b.memory.list_sessions(limit=limit),
        "current_session_id": b.session_id,
    }


@router.get("/api/sessions/last")
def get_last_session() -> dict[str, Any] | None:
    b = get_backend()
    return b.memory.get_last_session()


@router.post("/api/sessions")
def create_session(req: CreateSessionReq) -> dict[str, Any]:
    b = get_backend()
    session_id = b.memory.create_session(req.title)
    b.session_id = session_id
    b.memory.current_session_id = session_id
    return {"id": session_id, "title": req.title}


@router.patch("/api/sessions/{session_id}")
def patch_session(session_id: str, req: PatchSessionReq) -> dict[str, Any]:
    b = get_backend()
    if req.title is not None:
        b.memory.update_session_title(session_id, req.title)
    return {"status": "ok"}


@router.post("/api/sessions/{session_id}/title/generate")
def generate_session_title(session_id: str, req: GenerateTitleReq) -> dict[str, Any]:
    b = get_backend()
    session = b.memory.store.sessions.get_session(session_id)
    if session is None:
        raise HTTPException(404, "会话不存在")

    current_title = _normalize_title_text(session.get("title", ""))
    if current_title not in DEFAULT_SESSION_TITLES:
        return {"updated": False, "title": session["title"]}

    source_text = _normalize_title_text(req.text)
    first_message = b.memory.store.sessions.get_first_user_message(session_id)
    if (
        not source_text
        or b.memory.store.sessions.count_user_messages(session_id) != 1
        or first_message is None
        or _normalize_title_text(first_message["content"]) != source_text
    ):
        return {"updated": False, "title": session["title"]}

    fallback = _clean_generated_title("", source_text)
    title = fallback
    if len(source_text) > TITLE_GENERATION_THRESHOLD and b.llm is not None:
        prompt = (
            "根据用户输入生成一个简洁准确的中文会话标题。\n"
            "要求：\n"
            "1. 不超过20个字符\n"
            "2. 使用名词或动宾短语\n"
            "3. 保留重要技术名称\n"
            "4. 不使用引号、句号或“标题：”前缀\n"
            "5. 只输出标题本身\n\n"
            f"用户输入：\n{source_text[:TITLE_INPUT_MAX_CHARS]}"
        )
        try:
            generated = b.llm.complete_text(
                messages=[
                    {"role": "system", "content": "你是会话标题生成器，严格按要求只返回标题。"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
                max_tokens=None,
            )
            title = _clean_generated_title(generated, fallback)
        except Exception:
            b.logger.exception("生成会话标题失败，使用回退标题")

    updated = b.memory.store.sessions.update_default_title(session_id, title)
    if not updated:
        latest = b.memory.store.sessions.get_session(session_id)
        return {"updated": False, "title": latest["title"] if latest else title}
    return {"updated": True, "title": title}


@router.delete("/api/sessions/{session_id}")
def delete_session(session_id: str) -> dict[str, Any]:
    b = get_backend()
    ok = b.memory.delete_session(session_id)
    if not ok:
        raise HTTPException(404, "会话不存在")
    if b.session_id == session_id:
        last = b.memory.get_last_session()
        if last:
            b.session_id = last["id"]
        else:
            b.session_id = b.memory.create_session("新会话")
        b.memory.current_session_id = b.session_id
    return {
        "status": "ok",
        "current_session_id": b.session_id,
        "sessions": b.memory.list_sessions(limit=10),
    }


@router.post("/api/sessions/{session_id}/switch")
def switch_session(session_id: str) -> dict[str, Any]:
    b = get_backend()
    cur = b.session_id
    with b._runners_lock:
        runner = b._active_runners.pop(cur, None)
    if runner and runner.is_alive():
        try:
            runner.cancel(timeout=2.0)
        except Exception:
            pass
    b.session_id = session_id
    b.memory.current_session_id = session_id
    return {"status": "ok", "session_id": session_id}
