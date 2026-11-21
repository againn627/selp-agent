"""语音服务安装与进程管理 API。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status

from ..speech_manager import speech_manager

router = APIRouter()


@router.get("/api/speech/status")
def get_speech_status() -> dict[str, Any]:
    """语音运行时/依赖/模型的安装状态 + 服务进程状态。"""
    return {**speech_manager.get_status(), "service": speech_manager.process_status()}


@router.post("/api/speech/install", status_code=status.HTTP_202_ACCEPTED)
def install_speech(force: bool = False) -> dict[str, Any]:
    """后台安装语音运行时+依赖+模型；已有任务在跑返回 409。"""
    if not speech_manager.start_install(force=force):
        raise HTTPException(status_code=409, detail="语音安装任务正在进行")
    return {"accepted": True, **speech_manager.get_status()}


@router.post("/api/speech/uninstall")
def uninstall_speech_models() -> dict[str, Any]:
    """卸载语音模型（保留运行时和依赖）。"""
    result = speech_manager.uninstall_models()
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result.get("error", "无法卸载"))
    return result


@router.post("/api/speech/start")
def start_speech() -> dict[str, Any]:
    """启动语音服务进程（需先安装完成）。幂等。"""
    try:
        return speech_manager.start()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/speech/stop")
def stop_speech() -> dict[str, Any]:
    """停止语音服务进程。"""
    return speech_manager.stop()
