"""极简 SSE 事件订阅注册表（按 session_id 索引）。

设计要点（详见 docs/remote-access/SSE重连设计.md）：
- 不缓存历史、不编号、不追踪断点；历史一律以 messages 表为准。
- 事件产生时：有订阅者就推，没有订阅者就丢弃。
- 同一 session 同时只会有一个 run（由 RunManager.create 保证），
  所以用 session_id 作为 key 即可唯一定位当前的事件通道。
"""
from __future__ import annotations

import queue
import threading
from typing import Any


class RunEventHub:
    """session_id -> 订阅者队列集合 的内存注册表。"""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[queue.Queue]] = {}
        self._lock = threading.RLock()

    def subscribe(self, session_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._subscribers.setdefault(session_id, set()).add(q)
        return q

    def unsubscribe(self, session_id: str, q: queue.Queue) -> None:
        with self._lock:
            subscribers = self._subscribers.get(session_id)
            if subscribers is None:
                return
            subscribers.discard(q)
            if not subscribers:
                self._subscribers.pop(session_id, None)

    def publish(self, session_id: str, event: dict[str, Any]) -> None:
        """推送事件给该 session 的所有订阅者；无订阅者直接丢弃。"""
        with self._lock:
            subscribers = list(self._subscribers.get(session_id, ()))
        for q in subscribers:
            q.put(event)

    def close(self, session_id: str) -> None:
        """run 结束时通知所有订阅者结束，并清理该 session 的订阅集合。

        必须向队列投 None：session_stream 阻塞在 q.get()，只 pop 订阅引用
        不会唤醒它，手机端会一直卡在"处理中"（尤其订阅建立在 finished 之后时）。
        """
        with self._lock:
            subscribers = self._subscribers.pop(session_id, None) or ()
        for q in subscribers:
            q.put(None)


# 全局单例，与 BackendApp 生命周期解耦（纯内存，重启自然消失）。
hub = RunEventHub()
