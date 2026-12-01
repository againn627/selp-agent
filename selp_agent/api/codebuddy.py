"""Small UI API for the optional CodeBuddy model provider."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..llm.codebuddy.session import CodeBuddyError, CodeBuddySession, get_session
from ..llm.codebuddy.usage import get_usage
from ..config import get_providers


router = APIRouter(prefix="/api/providers/{provider_id}/codebuddy")


class StartLoginReq(BaseModel):
    site: str = "cn"


def _session(provider_id: str) -> CodeBuddySession:
    if not any(p["id"] == provider_id and p["type"] == "codebuddy" for p in get_providers()):
        raise HTTPException(404, "CodeBuddy 提供商不存在")
    return get_session(provider_id)


def _failure(exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=str(exc))


@router.get("/status")
def status(provider_id: str) -> dict:
    return _session(provider_id).status()


@router.post("/login")
def start_login(provider_id: str, req: StartLoginReq) -> dict:
    session = _session(provider_id)
    try:
        return session.start_login(req.site)
    except CodeBuddyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _failure(CodeBuddyError("CodeBuddy 登录初始化失败")) from exc


@router.get("/login/{state}")
def poll_login(provider_id: str, state: str) -> dict:
    session = _session(provider_id)
    try:
        return session.poll_login(state)
    except CodeBuddyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _failure(CodeBuddyError("CodeBuddy 登录查询失败")) from exc


@router.post("/logout")
def logout(provider_id: str) -> dict[str, str]:
    _session(provider_id).logout()
    return {"status": "ok"}


@router.get("/models")
def models(provider_id: str) -> dict:
    session = _session(provider_id)
    try:
        return {"models": session.models()}
    except CodeBuddyError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except Exception as exc:
        raise _failure(CodeBuddyError("无法读取 CodeBuddy 模型列表")) from exc


@router.get("/usage")
def usage(provider_id: str) -> dict:
    session = _session(provider_id)
    try:
        return {"usage": get_usage(session)}
    except CodeBuddyError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
