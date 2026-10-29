"""时间戳的统一展示格式。

模型上下文里的用户消息时刻、history_search 的 created_at 都用这一份实现，
避免同一语义在两处各写一遍格式化代码后逐渐漂移。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def _utc_offset_suffix(local: datetime) -> str:
    """本地时区偏移，形如 UTC+8、UTC+5:30、UTC-3。"""
    offset = local.utcoffset()
    if offset is None:
        return ""
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return f" UTC{sign}{hours}" if minutes == 0 else f" UTC{sign}{hours}:{minutes:02d}"


def format_timestamp(value: Any) -> str:
    """把 REAL 时间戳转成本地可读时间，如 2026-10-29 09:16 星期四 UTC+8。

    值缺失或无法解析时返回空串，调用方据此决定是否拼接。
    """
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    try:
        local = datetime.fromtimestamp(seconds).astimezone()
    except (OverflowError, OSError, ValueError):
        return ""
    return f"{local:%Y-%m-%d %H:%M} {WEEKDAYS[local.weekday()]}{_utc_offset_suffix(local)}"


def with_timestamp(rendered: str | list[dict], value: Any) -> str | list[dict]:
    """给已渲染的模型消息内容补上该条消息的发送时刻。

    rendered 是 render_content 的结果：纯文本消息为 str，带附件时为 parts 列表。
    时间戳并进第一段文本，保留 render_content 对空正文的默认提示文案。
    没有可用时间戳时原样返回。
    """
    stamp = format_timestamp(value)
    if not stamp:
        return rendered
    prefix = f"[{stamp}]\n"
    if isinstance(rendered, str):
        return prefix + rendered
    if not rendered:
        return prefix.rstrip("\n")
    first = rendered[0]
    if isinstance(first, dict) and first.get("type") == "text":
        return [{"type": "text", "text": prefix + str(first.get("text", ""))}, *rendered[1:]]
    return [{"type": "text", "text": prefix.rstrip("\n")}, *rendered]
