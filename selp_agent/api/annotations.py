"""选中文字备注的增删改查 API。

备注锚点由前端按来源原文计算，后端只做持久化；长备注正文由 AnnotationStore
自动落盘，接口层对上层保持统一的 note_text 视图。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .._backend_ref import get_backend

router = APIRouter()


class AnnotationIn(BaseModel):
    session_id: str | None = None
    message_id: str | None = None
    target_path: str | None = None
    anchor_start: int = Field(ge=0)
    anchor_end: int = Field(ge=0)
    selected_text: str = Field(min_length=1)
    note_text: str = ""


class NoteUpdateIn(BaseModel):
    note_text: str = ""


def _store():
    return get_backend().store.annotations


@router.get("/api/annotations")
def list_annotations(
    session_id: str | None = Query(default=None),
    target_path: str | None = Query(default=None),
) -> dict:
    """按会话或文件列出备注；都不传则返回全部。"""
    return {"annotations": _store().list(session_id=session_id, target_path=target_path)}


@router.post("/api/annotations")
def add_annotation(body: AnnotationIn) -> dict:
    if body.anchor_end < body.anchor_start:
        raise HTTPException(400, "选区结束位置不能早于起始位置")
    if not body.message_id and not body.target_path:
        raise HTTPException(400, "备注缺少来源锚点")
    return _store().add(
        session_id=body.session_id or None,
        message_id=body.message_id or None,
        target_path=body.target_path or None,
        anchor_start=body.anchor_start,
        anchor_end=body.anchor_end,
        selected_text=body.selected_text,
        note_text=body.note_text,
    )


@router.patch("/api/annotations/{annotation_id}")
def update_annotation(annotation_id: str, body: NoteUpdateIn) -> dict:
    result = _store().update_note(annotation_id, body.note_text)
    if result is None:
        raise HTTPException(404, "备注不存在")
    return result


@router.delete("/api/annotations/{annotation_id}")
def delete_annotation(annotation_id: str) -> dict:
    _store().delete(annotation_id)
    return {"ok": True}
