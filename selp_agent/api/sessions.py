"""Project-bound session management."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .._backend_ref import get_backend
from ..agent.plan import build_plan_context
from ..global_events import bus as events
from ..config import load_config_dict, get_providers
from .providers import ActiveModel, _check_active


router = APIRouter()
DEFAULT_SESSION_TITLES = {"默认会话", "新会话", ""}
TITLE_GENERATION_THRESHOLD = 10
TITLE_MAX_CHARS = 20
TITLE_INPUT_MAX_CHARS = 2000


class CreateSessionReq(BaseModel):
    project_id: str = "default"
    title: str = "新会话"
    model: ActiveModel | None = None


class PatchSessionReq(BaseModel):
    title: str | None = None


class ArchiveSessionReq(BaseModel):
    archived: bool


class GenerateTitleReq(BaseModel):
    text: str


class MoveSessionReq(BaseModel):
    project_id: str


class ForkSessionReq(BaseModel):
    message_id: int


def _normalize(text: str) -> str:
    return " ".join(text.strip().split())


def _clean_title(text: str, fallback: str) -> str:
    title = _normalize(text)
    for prefix in ("标题：", "标题:"):
        if title.startswith(prefix):
            title = title[len(prefix):].strip()
    title = title.strip("\"'“”‘’《》〈〉【】").rstrip("。！？.!?；;：:") or fallback
    return title if len(title) <= TITLE_MAX_CHARS else f"{title[:TITLE_MAX_CHARS - 1].rstrip()}…"


@router.get("/api/sessions")
def list_sessions(
    limit: int = Query(500, ge=1, le=2000),
    project_id: str | None = None,
) -> dict[str, Any]:
    backend = get_backend()
    sessions = backend.store.sessions.list_sessions(limit=limit, project_id=project_id)
    # 内存活跃 run 与库里 status='running' 取并集：内存是即时态，库是持久化态，
    # 任一为真都算运行中，避免重启/事件时序差导致一端显示另一端不显示。
    active = backend.run_manager.active_session_ids() | backend.store.sessions.running_session_ids()
    for session in sessions:
        session["running"] = session["id"] in active
    return {"sessions": sessions}


@router.get("/api/sessions/archived")
def list_archived_sessions() -> dict[str, Any]:
    return {"sessions": get_backend().store.sessions.list_archived_sessions()}


@router.put("/api/sessions/{session_id}/archive")
def set_session_archived(session_id: str, req: ArchiveSessionReq) -> dict[str, Any]:
    backend = get_backend()
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    if req.archived and backend.run_manager.is_running(session_id):
        raise HTTPException(409, "会话正在运行，完成后才能归档")
    backend.store.sessions.set_archived(session_id, req.archived)
    events.publish("session.archived" if req.archived else "session.restored", session_id=session_id)
    return {"status": "ok", "archived": req.archived}


@router.get("/api/sessions/{session_id}/context-tokens")
def get_context_tokens(session_id: str) -> dict[str, Any]:
    """Return the estimated token count for the next request in this session."""
    backend = get_backend()
    session = backend.store.sessions.get_session(session_id)
    if not session:
        raise HTTPException(404, "会话不存在")
    try:
        project = backend.get_project_context(session["project_id"])
        memory = backend.memory_for_project(project)
        backend.build_tools(memory, session_id)
        llm, _ = backend.create_llm(session_id=session_id)
        stored_tokens = session.get("context_tokens")
        if stored_tokens is not None:
            backend.logger.info(
                "上下文 token 使用会话缓存值: session_id=%s tokens=%s estimated=%s",
                session_id,
                stored_tokens,
                session.get("context_tokens_estimated", True),
            )
            return {
                "tokens": stored_tokens,
                "context_limit": memory.compact_threshold,
                "estimated": bool(session.get("context_tokens_estimated", True)),
                "cache_hit_rate": backend.store.sessions.get_cache_hit_rate(session_id),
            }
        system_prompt = backend.build_system_prompt_for_project(project, memory)
        plan = backend.store.plans.get_current_plan(session_id)
        if plan_context := build_plan_context(plan):
            system_prompt += f"\n\n{plan_context}"
        tokens = memory.estimate_context_tokens(session_id, system_prompt, llm)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    backend.logger.info(
        "上下文 token 使用本地估算值: session_id=%s tokens=%s",
        session_id,
        tokens,
    )
    backend.store.sessions.update_context_tokens(session_id, tokens, estimated=True)
    return {"tokens": tokens, "context_limit": memory.compact_threshold, "estimated": True,
            "cache_hit_rate": backend.store.sessions.get_cache_hit_rate(session_id)}


@router.post("/api/sessions")
def create_session(req: CreateSessionReq) -> dict[str, Any]:
    backend = get_backend()
    if not backend.store.projects.get(req.project_id):
        raise HTTPException(404, "项目不存在")
    model = req.model.model_dump() if req.model else load_config_dict().get("llm", {}).get("active")
    _check_active(get_providers(), model)
    session_id = backend.store.sessions.create_session(req.project_id, req.title, model=model)
    events.publish("session.created", session_id=session_id, project_id=req.project_id)
    return {"id": session_id, "project_id": req.project_id, "title": req.title}


@router.get("/api/sessions/{session_id}/model")
def get_session_model(session_id: str) -> dict:
    backend = get_backend()
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    return {"model": backend.store.sessions.get_model(session_id)}


@router.put("/api/sessions/{session_id}/model")
def set_session_model(session_id: str, req: ActiveModel) -> dict:
    backend = get_backend()
    with backend.run_manager._lock:
        if not backend.store.sessions.get_session(session_id):
            raise HTTPException(404, "会话不存在")
        if backend.run_manager.is_running(session_id):
            raise HTTPException(409, "会话正在运行，结束后才能切换模型")
        model = req.model_dump()
        _check_active(get_providers(), model)
        backend.store.sessions.set_model(session_id, model)
    events.publish("session.model.changed", session_id=session_id)
    return {"model": model}


@router.patch("/api/sessions/{session_id}")
def patch_session(session_id: str, req: PatchSessionReq) -> dict[str, Any]:
    backend = get_backend()
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    if req.title is not None:
        title = req.title.strip()
        if not title:
            raise HTTPException(400, "会话标题不能为空")
        backend.store.sessions.update_title(session_id, title)
        events.publish("session.title_changed", session_id=session_id, title=title)
    return {"status": "ok"}


@router.post("/api/sessions/{session_id}/title/generate")
def generate_session_title(session_id: str, req: GenerateTitleReq) -> dict[str, Any]:
    backend = get_backend()
    session = backend.store.sessions.get_session(session_id)
    if not session:
        raise HTTPException(404, "会话不存在")
    if _normalize(session["title"]) not in DEFAULT_SESSION_TITLES:
        return {"updated": False, "title": session["title"]}

    source = _normalize(req.text)
    first = backend.store.sessions.get_first_user_message(session_id)
    has_attachments = bool(first and first.get("attachments"))
    if (
        not source and not has_attachments
        or backend.store.sessions.count_user_messages(session_id) != 1
        or not first
        or _normalize(first["content"]) != source
    ):
        return {"updated": False, "title": session["title"]}

    fallback = _clean_title("", source or "附件分析")
    title = fallback
    if len(source) > TITLE_GENERATION_THRESHOLD:
        try:
            # 标题是简单任务：显式关思考，避免慢/费 token，也避免思考内容干扰输出。
            llm, model_ref = backend.create_llm(reasoning_effort="none", session_id=session_id)

            def on_title_usage(info: dict) -> None:
                provider_id, model_id = model_ref.split(":", 1) if ":" in model_ref else (None, model_ref or None)
                try:
                    backend.store.usage.record(
                        run_id=None,
                        session_id=session_id,
                        project_id=session.get("project_id"),
                        provider_id=provider_id,
                        model_id=model_id,
                        started_at=time.time(),
                        prompt_tokens=info.get("prompt_tokens") or 0,
                        cached_tokens=info.get("cached_tokens"),
                        completion_tokens=info.get("completion_tokens") or 0,
                        scene="title",
                        owner_key=f"title:{session_id}",
                    )
                except Exception:
                    backend.logger.exception("记录标题生成用量失败")

            generated = llm.complete_text(
                on_usage=on_title_usage,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是会话标题生成器，根据用户的一条消息生成一个简短标题。"
                            "规则：只输出标题本身，绝不回答或解释用户的问题；"
                            "标题用名词性短语，不超过20个汉字；"
                            "不要加引号、标点、「标题：」前缀或换行。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            "请为下面这条用户消息生成标题，只输出标题本身：\n"
                            f"<user_message>\n{source[:TITLE_INPUT_MAX_CHARS]}\n</user_message>"
                        ),
                    },
                ],
                temperature=0.2,
                max_tokens=None,
            )
            title = _clean_title(generated, fallback)
        except Exception:
            backend.logger.exception("生成会话标题失败，使用回退标题")

    updated = backend.store.sessions.update_default_title(session_id, title)
    latest = backend.store.sessions.get_session(session_id)
    if updated:
        events.publish("session.title_changed", session_id=session_id, title=latest["title"] if latest else title)
    return {"updated": updated, "title": latest["title"] if latest else title}


@router.post("/api/sessions/{session_id}/move")
def move_session(session_id: str, req: MoveSessionReq) -> dict[str, Any]:
    backend = get_backend()
    # Use the same lock order as run creation: a send must not start in the
    # old project between the running check and the ownership change.
    with backend.run_manager._lock, backend.store.transaction():
        session = backend.store.sessions.get_session(session_id)
        if not session:
            raise HTTPException(404, "会话不存在")
        if not backend.store.projects.get(req.project_id):
            raise HTTPException(404, "目标项目不存在")
        if session["project_id"] == req.project_id:
            return {"status": "ok", "project_id": req.project_id}
        if backend.run_manager.is_running(session_id):
            raise HTTPException(409, "会话正在运行，完成后才能移动")
        if not backend.store.sessions.move_session(session_id, req.project_id):
            raise HTTPException(404, "会话不存在")
    events.publish("session.moved", session_id=session_id, project_id=req.project_id)
    return {"status": "ok", "project_id": req.project_id}


@router.post("/api/sessions/{session_id}/fork")
def fork_session(session_id: str, req: ForkSessionReq) -> dict[str, Any]:
    """以某条消息为分支点新建会话，并复制到该消息（含）为止的全部内容。"""
    backend = get_backend()
    if not backend.store.sessions.get_session(session_id):
        raise HTTPException(404, "会话不存在")
    # 分支点是已落库的消息，运行中也能安全快照；正在跑的内容不在分支范围内。
    try:
        result = backend.store.sessions.fork_session(session_id, req.message_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    events.publish("session.created", session_id=result.get("id", ""), project_id=result.get("project_id", ""))
    return result


@router.delete("/api/sessions/{session_id}")
def delete_session(session_id: str) -> dict[str, Any]:
    backend = get_backend()
    if backend.run_manager.is_running(session_id) and not backend.run_manager.cancel_session(session_id):
        raise HTTPException(409, "会话任务仍在停止中，请稍后重试")
    session = backend.store.sessions.get_session(session_id)
    if not session:
        raise HTTPException(404, "会话不存在")
    memory = backend.memory_for_project(session["project_id"])
    if not memory.delete_session(session_id):
        raise HTTPException(404, "会话不存在")
    events.publish("session.deleted", session_id=session_id)
    return {"status": "ok"}
