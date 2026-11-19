"""手机端文件上传：把文件落到电脑上的 app/uploads/<日期>/，返回可复用的绝对路径。

上传后的文件与桌面端附件走同一条链路：手机端拿到 path 后放进 SendMessageReq.attachments，
由 chat.py 的 _prepare_attachments 统一校验，图片再转存到 attachments/ 供模型查看。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile

from ..attachments import AttachmentError, store_upload

router = APIRouter()


@router.post("/api/attachments/upload")
async def upload_attachment(file: UploadFile = File(...)) -> dict[str, Any]:
    """接收一个上传文件，落盘后返回 {type, path, name}，可直接塞进消息附件。"""
    try:
        data = await file.read()
    except Exception as exc:
        raise HTTPException(400, f"读取上传文件失败: {exc}") from exc
    try:
        target = store_upload(file.filename or "file", data)
    except AttachmentError as exc:
        raise HTTPException(400, str(exc)) from exc

    suffix = Path(target.name).suffix.lower()
    kind = "image" if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"} else "file"
    return {"type": kind, "path": str(target), "name": target.name, "size": len(data)}
