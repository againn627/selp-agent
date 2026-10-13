"""Small UI API for the optional CodeBuddy model provider."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..llm.codebuddy.session import CodeBuddyError, session
from ..llm.codebuddy.usage import get_usage


router = APIRouter(prefix="/api/providers/codebuddy")


class StartLoginReq(BaseModel):
    site: str = "cn"


def _failure(exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=str(exc))


@router.get("/status")
def status() -> dict:
    return session.status()


@router.post("/login")
def start_login(req: StartLoginReq) -> dict:
    try:
        return session.start_login(req.site)
    except CodeBuddyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _failure(CodeBuddyError("CodeBuddy 登录初始化失败")) from exc


@router.get("/login/{state}")
def poll_login(state: str) -> dict:
    try:
        return session.poll_login(state)
    except CodeBuddyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _failure(CodeBuddyError("CodeBuddy 登录查询失败")) from exc


@router.post("/logout")
def logout() -> dict[str, str]:
    session.logout()
    return {"status": "ok"}


@router.get("/models")
def models() -> dict:
    try:
        return {"models": session.models()}
    except CodeBuddyError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except Exception as exc:
        raise _failure(CodeBuddyError("无法读取 CodeBuddy 模型列表")) from exc


@router.get("/usage")
def usage() -> dict:
    try:
        return {"usage": get_usage()}
    except CodeBuddyError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
