"""User interactions, credential settings and desktop browser transport."""
import hmac
import os

from fastapi import APIRouter, HTTPException, WebSocket
from pydantic import BaseModel, Field
from jsonschema import ValidationError

from .._backend_ref import get_backend
from ..global_events import bus as events

router = APIRouter()


class FormResponse(BaseModel):
    status: str
    values: dict = Field(default_factory=dict)
    note: str = ""


@router.get("/api/sessions/{session_id}/interactions")
def interactions(session_id: str):
    return {"requests": get_backend().interactions.list(session_id)}


@router.get("/api/interactions/pending")
def pending_interactions():
    """跨会话列出等待用户填写的请求，前端用它做侧栏标记、角标和通知。"""
    return {"requests": get_backend().interactions.list_pending()}


@router.post("/api/sessions/{session_id}/interactions/{request_id}")
def respond(session_id: str, request_id: str, body: FormResponse):
    try:
        get_backend().interactions.respond(request_id, session_id, body.status, body.values, body.note)
        # 通知其它端“用户输入已填写”，让各端即时刷新待填状态；保留轮询作兜底。
        events.publish("interaction.responded", session_id=session_id, request_id=request_id)
        return {"status": "ok"}
    except (ValueError, ValidationError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/api/credentials")
def list_credentials():
    return {"credentials": get_backend().credentials.list()}


@router.get("/api/credentials/{credential_id}")
def get_credential(credential_id: str):
    try:
        return get_backend().credentials.get(credential_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


class CredentialInput(BaseModel):
    name: str
    password: str
    username: str = ""
    url: str = ""
    notes: str = ""
    credential_id: str = ""


@router.post("/api/credentials")
def save_credential(body: CredentialInput):
    try:
        return get_backend().credentials.save(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/api/credentials/{credential_id}")
def delete_credential(credential_id: str):
    get_backend().credentials.delete(credential_id)
    return {"status": "ok"}


@router.websocket("/api/browser/connect")
async def browser_connect(socket: WebSocket):
    token = os.environ.get("SELPA_BROWSER_TOKEN", "")
    if not token or not hmac.compare_digest(socket.headers.get("authorization", ""), f"Bearer {token}"):
        await socket.close(code=1008)
        return
    await socket.accept()
    await get_backend().browser.connect(socket)
