"""共享运行环境状态与安装 API。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from ..runtime_manager import shared_runtime


router = APIRouter()


class InstallRuntimeReq(BaseModel):
    component: Literal["python", "node", "shell", "all"] = "all"
    force: bool = False


@router.get("/api/runtime")
def get_runtime_status() -> dict:
    return shared_runtime.get_status()


@router.post("/api/runtime/install", status_code=status.HTTP_202_ACCEPTED)
def install_runtime(req: InstallRuntimeReq) -> dict:
    if not shared_runtime.start_install(req.component, force=req.force):
        raise HTTPException(status_code=409, detail="已有运行环境安装任务正在进行")
    return {"accepted": True, **shared_runtime.get_status()}
