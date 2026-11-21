"""外部服务（按能力 kind 区分）的配置与启停 API。

一个 kind 对应前端一处固定 UI，配置项与启停逻辑对所有 kind 一致，
因此这里只有一套路由，不按业务各写一份。
"""
from __future__ import annotations

from typing import Any

import base64
import json
import urllib.error
import urllib.request
import uuid

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from .._backend_ref import get_backend
from ..config import load_config_dict
from ..speech_manager import speech_manager


router = APIRouter()

# asr/tts 是内置语音能力：进程由 SpeechManager 托管，start/stop/status 走它，
# 其余（配置、预热、释放、转写、播报）仍走通用 ServiceProvider + 8765 代理。
_SPEECH_KINDS = {"asr", "tts"}


def _speech_enabled() -> bool:
    """语音模块总开关；关闭时语音输入、播报都不可用。"""
    ui = load_config_dict().get("ui", {}) or {}
    return ui.get("speech_enabled", True) is not False


class ServiceConfigReq(BaseModel):
    base_url: str | None = None
    token: str | None = None
    health_path: str | None = None
    warmup_path: str | None = None
    release_path: str | None = None
    start_command: str | None = None
    stop_command: str | None = None
    timeout: int | None = None


def _provider(kind: str):
    try:
        return get_backend().services.get(kind)
    except KeyError as exc:
        raise HTTPException(404, f"没有这个能力: {kind}") from exc


@router.get("/api/services")
def list_services() -> dict[str, Any]:
    """能力清单：前端据此知道有哪些固定 UI 槽位，Skill 据此知道能装哪些服务。"""
    return {"services": get_backend().services.describe_all()}


@router.get("/api/services/{kind}/config")
def get_service_config(kind: str) -> dict[str, Any]:
    return _provider(kind).load_config()


@router.put("/api/services/{kind}/config")
def save_service_config(kind: str, req: ServiceConfigReq) -> dict[str, Any]:
    values = {key: value for key, value in req.model_dump().items() if value is not None}
    if "base_url" in values:
        base_url = str(values["base_url"]).strip()
        if not base_url.startswith(("http://", "https://")):
            raise HTTPException(400, "服务地址必须以 http:// 或 https:// 开头")
    return _provider(kind).save_config(values)


@router.get("/api/services/{kind}/status")
def get_service_status(kind: str) -> dict[str, Any]:
    if kind in _SPEECH_KINDS:
        proc = speech_manager.process_status()
        # 复用通用状态结构里的字段，前端 ServiceSettings 只认这些键
        return {
            **_provider(kind).describe(),
            "reachable": proc["running"],
            "authorized": True,
            "healthy": proc["running"],
            "base_url": proc["base_url"],
            "can_start": True, "can_stop": True,
            "process_alive": proc["process_alive"],
            "error": "" if proc["running"] else "语音服务未启动",
            "log_file": proc["log_file"],
        }
    return _provider(kind).status()


@router.post("/api/services/{kind}/test")
def test_service(kind: str, req: ServiceConfigReq | None = None) -> dict[str, Any]:
    """用界面上当前填写的值探测，不必先保存。"""
    values = req.model_dump() if req else {}
    return _provider(kind).probe_with({key: value for key, value in values.items() if value is not None})


@router.post("/api/services/{kind}/start")
def start_service(kind: str) -> dict[str, Any]:
    if kind in _SPEECH_KINDS:
        try:
            return speech_manager.start()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
    try:
        return _provider(kind).start()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/services/{kind}/stop")
def stop_service(kind: str) -> dict[str, Any]:
    if kind in _SPEECH_KINDS:
        return speech_manager.stop()
    try:
        return _provider(kind).stop()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/services/{kind}/warmup")
def warmup_service(kind: str) -> dict[str, Any]:
    """让服务准备好干活（加载模型），耗时由服务实现决定。"""
    return _provider(kind).warmup()


@router.post("/api/services/{kind}/release")
def release_service(kind: str) -> dict[str, Any]:
    """让服务释放资源（卸模型），进程保留。"""
    return _provider(kind).release()


@router.post("/api/services/{kind}/transcribe")
async def transcribe_service(
    kind: str,
    file: UploadFile = File(...),
    language: str | None = Form(default=None),
) -> dict[str, Any]:
    """把手机录的 WAV 转发给本机语音服务转写。

    令牌只保存在后端配置里，不返回给手机端；手机端只拿到转写后的文字。
    只放行配置了转写契约的服务（当前即 asr），避免被当成任意 URL 代理。
    """
    if not _speech_enabled():
        raise HTTPException(409, "语音功能已关闭")
    provider = _provider(kind)
    if not provider.capability.contract or "/v1/audio/transcriptions" not in provider.capability.contract:
        raise HTTPException(400, f"{kind} 不支持语音转写")
    config = provider.load_config()
    base_url = str(config.get("base_url") or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise HTTPException(400, "语音服务地址未配置")
    token = str(config.get("token") or "")
    timeout = int(config.get("timeout") or 60)

    data = await file.read()
    boundary = f"----selpa-{uuid.uuid4().hex}"
    parts: list[bytes] = []
    parts.append(f"--{boundary}\r\n".encode())
    parts.append(
        (
            'Content-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
            'Content-Type: audio/wav\r\n\r\n'
        ).encode()
    )
    parts.append(data)
    parts.append(b"\r\n")
    if language:
        parts.append(f"--{boundary}\r\n".encode())
        parts.append(b'Content-Disposition: form-data; name="language"\r\n\r\n')
        parts.append(language.encode("utf-8"))
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    payload = b"".join(parts)

    request = urllib.request.Request(
        f"{base_url}/v1/audio/transcriptions",
        data=payload,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except (ValueError, AttributeError):
            pass
        raise HTTPException(exc.code if exc.code in (400, 401, 413) else 502, f"语音服务返回错误：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HTTPException(502, f"无法连接语音服务：{exc}") from exc

    try:
        text = str(json.loads(body).get("text", "")).strip()
    except ValueError as exc:
        raise HTTPException(502, "语音服务返回了无法解析的结果") from exc
    return {"text": text}


class SpeechReq(BaseModel):
    text: str
    sid: int = 0
    speed: float = 1.0


@router.post("/api/services/{kind}/speech")
def speech_service(kind: str, req: SpeechReq):
    """把文字转发给 TTS 服务合成语音，返回 audio/wav。

    令牌只保存在后端配置里，不返回给前端；只放行配置了播报契约的服务。
    """
    if not _speech_enabled():
        raise HTTPException(409, "语音功能已关闭")
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "播报文本为空")
    provider = _provider(kind)
    if not provider.capability.contract or "/v1/tts/speech" not in provider.capability.contract:
        raise HTTPException(400, f"{kind} 不支持语音播报")
    config = provider.load_config()
    base_url = str(config.get("base_url") or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise HTTPException(400, "语音服务地址未配置")
    token = str(config.get("token") or "")
    timeout = int(config.get("timeout") or 60)

    payload = json.dumps(
        {"text": text, "sid": req.sid, "speed": req.speed}, ensure_ascii=False
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/v1/tts/speech",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            audio = response.read()
            content_type = response.headers.get("Content-Type", "audio/wav")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except (ValueError, AttributeError):
            pass
        raise HTTPException(exc.code if exc.code in (400, 401, 403, 413) else 502, f"语音服务返回错误：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HTTPException(502, f"无法连接语音服务：{exc}") from exc

    # 返回 base64 JSON 而不是二进制流：桌面端 Electron 的 api:post 与手机端通用请求
    # 都固定按 JSON 解析，这样两端共用一条路径，不必为音频单独开 IPC 通道。
    return {
        "audio": base64.b64encode(audio).decode("ascii"),
        "content_type": content_type or "audio/wav",
    }
