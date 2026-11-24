"""Token 用量统计接口（纯 token，无价格）。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from .._backend_ref import get_backend

router = APIRouter()


def _date_params(date_from, date_to, project_id, model_id):
    return dict(date_from=date_from, date_to=date_to, project_id=project_id, model_id=model_id)


@router.get("/api/usage/session/{session_id}/summary")
def session_summary(session_id: str) -> dict:
    """会话级用量汇总：累计 token/轮数 + 最近一轮，供底部 hover。"""
    backend = get_backend()
    return backend.store.usage.get_session_summary(session_id)


@router.get("/api/usage/by-runs")
def by_runs(run_ids: str = Query(default="", description="逗号分隔的 run_id")) -> dict:
    """批量按 run 取主对话用量，供历史消息按 run_id 挂每轮图标。"""
    backend = get_backend()
    ids = [item.strip() for item in run_ids.split(",") if item.strip()]
    return {"records": backend.store.usage.get_by_runs(ids)}


@router.get("/api/usage/run/{run_id}/scenes")
def run_scenes(run_id: str) -> dict:
    """一轮归属的所有场景账（主对话 + 子 Agent），单独看子 Agent 消耗。"""
    backend = get_backend()
    rows = backend.store.usage.get_run_scenes(run_id)
    return {"records": rows, "total": backend.store.usage.get_run_total(run_id)}


@router.get("/api/usage/daily")
def daily(
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    model_id: str | None = Query(default=None),
    scene: str | None = Query(default=None),
) -> dict:
    """按本地日聚合的用量统计。"""
    backend = get_backend()
    return {
        "days": backend.store.usage.daily(
            **_date_params(date_from, date_to, project_id, model_id), scene=scene
        )
    }


@router.get("/api/usage/scenes")
def scenes(
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    model_id: str | None = Query(default=None),
) -> dict:
    """按场景聚合 token，供「哪一块最费」分析。"""
    backend = get_backend()
    return {
        "scenes": backend.store.usage.scene_breakdown(
            **_date_params(date_from, date_to, project_id, model_id)
        )
    }


@router.get("/api/usage/sessions")
def sessions_report(
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    model_id: str | None = Query(default=None),
) -> dict:
    """按会话分组的用量（带会话标题），明细区第一级。"""
    backend = get_backend()
    return {
        "sessions": backend.store.usage.by_session(
            **_date_params(date_from, date_to, project_id, model_id)
        )
    }


@router.get("/api/usage/records")
def records(
    day: str | None = Query(default=None),
    session_id: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    model_id: str | None = Query(default=None),
    scene: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=200, ge=1, le=500),
) -> dict:
    """用量明细（分页），带会话标题和用户输入。支持按会话/场景/某天筛选。"""
    backend = get_backend()
    return backend.store.usage.records(
        day=day, session_id=session_id, project_id=project_id, model_id=model_id,
        scene=scene, date_from=date_from, date_to=date_to, page=page, page_size=page_size,
    )


@router.get("/api/usage/records/{record_id}")
def record_detail(record_id: int) -> dict:
    """单轮用量详情。"""
    backend = get_backend()
    item = backend.store.usage.get_record(record_id)
    if not item:
        raise HTTPException(404, "用量记录不存在")
    return item
