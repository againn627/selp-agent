"""运行中补充消息：内存队列、交付与模型侧标记。

补充消息是当前任务的一次约束变更，不是新一轮对话：
  - 落库复用 messages 表，role='user'、kind='supplement'；
  - 只在每轮模型请求之前交付（交付那一刻才落库），保证 DB 顺序等于模型看到的顺序；
  - 不打断正在执行的工具批次、子 Agent，也不打断正在流式输出的正文；
  - 同一批工具整批下发、整批执行完；暂停只阻止“下一批”开始；
  - 模型已经给出最终答复时，补充直接丢弃并通知前端，不延长任务。
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable

from ..logging_utils import get_logger

SUPPLEMENT_MARKER = "【用户补充，调整当前任务】"

# 丢弃原因，前端据此决定提示文案。
REASON_COMPLETED = "completed"
REASON_CANCELLED = "cancelled"
REASON_ERROR = "error"

# 工具批次执行前的等待结果。
WAIT_GO = "go"        # 照常执行
WAIT_ABORT = "abort"  # 任务已取消或 run 已收口

# 暂停兜底上限：前端崩溃或重开窗口丢了暂停态时，不能让任务永久停摆。
PAUSE_TIMEOUT_SECONDS = 600.0


def format_supplement_text(text: str) -> str:
    """模型读到的补充正文；落库保留原文。"""
    body = (text or "").strip()
    return f"{SUPPLEMENT_MARKER}\n{body}".rstrip() if body else SUPPLEMENT_MARKER


class SupplementInbox:
    """一次 run 内的补充队列。

    emit   : 向当前 SSE 流推送事件
    record : 落库回调，签名 (text, attachments, created_at, request_id, quotes) -> message_id
    """

    def __init__(
        self,
        session_id: str,
        emit: Callable[[dict[str, Any]], None] | None = None,
        record: Callable[[str, list[dict[str, Any]], float, str, list[dict[str, Any]]], int] | None = None,
    ) -> None:
        self.session_id = session_id
        self._emit = emit
        self._record = record
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._items: list[dict[str, Any]] = []
        self._closed = False
        # 暂停只卡批次边界：已开跑的整批工具走完，下一批不再开始。
        self._paused = False

    def configure(
        self,
        emit: Callable[[dict[str, Any]], None] | None,
        record: Callable[[str, list[dict[str, Any]], float, str, list[dict[str, Any]]], int] | None,
    ) -> None:
        """接入 SSE 推送与落库回调；run 创建时还不知道这两者。"""
        self._emit = emit
        self._record = record

    def submit(self, text: str, attachments: list[dict[str, Any]] | None = None, item_id: str | None = None,
               quotes: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        """入队并立刻通知前端已收到；不打断任何正在执行的动作。

        run 已结束（收口后）返回 None，避免消息滞留在已经没人消费的队列里。
        """
        item: dict[str, Any] = {
            "id": item_id or uuid.uuid4().hex,
            "text": text,
            "attachments": attachments or [],
            "quotes": quotes or [],
            "message_id": None,
            # 用户实际发送时刻；落库可能晚到下一轮请求之前，不能用落库时间代替。
            "created_at": time.time(),
        }
        with self._lock:
            if self._closed:
                return None
            self._items.append(item)
            pending = len(self._items)
        self._push({
            "type": "supplement_received",
            "id": item["id"],
            "text": text,
            "attachments": item["attachments"],
            "quotes": item["quotes"],
            "pending": pending,
        })
        # 暂停中提交补充：用户已经把要求说清楚了，直接放行，下一轮按补充重新规划。
        with self._cond:
            if self._paused:
                self._paused = False
                self._cond.notify_all()
        self._push({"type": "paused", "value": False})
        return item

    def withdraw(self, item_id: str) -> bool:
        """生效前撤回：只对还没被交付的补充有效。"""
        with self._lock:
            for index, item in enumerate(self._items):
                if item["id"] == item_id:
                    self._items.pop(index)
                    break
            else:
                return False
        self._push({"type": "supplement_withdrawn", "id": item_id})
        return True

    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._items)

    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def take(self) -> list[dict[str, Any]]:
        with self._lock:
            items, self._items = self._items, []
        return items

    def deliver(self) -> list[dict[str, Any]]:
        """每轮模型请求前交付：先落库再通知已应用，返回带 message_id 的条目。

        落库失败不能只记日志就把用户输入丢掉：仍把它交给模型并告知前端，
        只丢掉 message_id（历史重新加载时才缺这一条）。
        """
        items = self.take()
        for item in items:
            if self._record is not None:
                try:
                    item["message_id"] = self._record(item["text"], item["attachments"], item["created_at"], item["id"], item["quotes"])
                except Exception:
                    get_logger("selp_agent.agent.supplement").exception(
                        "持久化补充消息失败: session_id=%s", self.session_id,
                    )
            self._push({
                "type": "supplement_applied",
                "id": item["id"],
                "text": item["text"],
                "attachments": item["attachments"],
                "quotes": item["quotes"],
                "message_id": item["message_id"],
            })
        return items

    def pause(self) -> bool:
        """暂停发起新工具批次（正在执行的批次和子 Agent 继续跑完）。

        run 已收口时返回 False，避免前端以为暂停生效。
        """
        with self._cond:
            if self._closed:
                return False
            self._paused = True
            return True

    def resume(self) -> bool:
        """恢复发起新工具批次；返回之前是否处于暂停。"""
        with self._cond:
            paused = self._paused
            self._paused = False
            self._cond.notify_all()
            return paused

    def wait_batch(self, cancelled: dict[str, bool] | None = None) -> str:
        """工具批次开跑前调用：暂停时阻塞，直到用户恢复、提交补充或任务收口。

        带超时轮询取消标志：停止请求不经过队列，不会漏唤醒；
        暂停超过 PAUSE_TIMEOUT_SECONDS 自动恢复，避免前端异常时把任务卡死。
        """
        deadline = time.monotonic() + PAUSE_TIMEOUT_SECONDS
        with self._cond:
            while self._paused and not self._closed:
                if cancelled and cancelled.get("value"):
                    return WAIT_ABORT
                if time.monotonic() >= deadline:
                    self._paused = False
                    get_logger("selp_agent.agent.supplement").warning(
                        "暂停超过上限自动恢复: session_id=%s", self.session_id,
                    )
                    break
                self._cond.wait(0.2)
            if self._closed or (cancelled and cancelled.get("value")):
                return WAIT_ABORT
            return WAIT_GO

    def discard_pending(self, reason: str) -> list[dict[str, Any]]:
        """丢弃未交付的补充并通知前端（不关闭队列，run 收口时还会再关一次）。

        用于模型已经给出最终答复、本次运行不再接受补充的情况。
        """
        return self._drain(reason)

    def reject_all(self, reason: str = REASON_CANCELLED) -> list[dict[str, Any]]:
        """run 结束或被停止时丢弃未交付的补充，并关闭队列。

        关闭后投递补充返回 None，由接口回 409，不会出现“已入队但永远不会被消费”的悬挂状态。
        """
        with self._cond:
            self._closed = True
            self._paused = False
            self._cond.notify_all()
        return self._drain(reason)

    def _drain(self, reason: str) -> list[dict[str, Any]]:
        with self._lock:
            items, self._items = self._items, []
        for item in items:
            self._push({
                "type": "supplement_rejected",
                "id": item["id"],
                "text": item["text"],
                "attachments": item["attachments"],
                "quotes": item["quotes"],
                "reason": reason,
            })
        return items

    def _push(self, event: dict[str, Any]) -> None:
        if self._emit is None:
            return
        try:
            self._emit(event)
        except Exception:  # 事件推送失败不能影响任务
            pass
