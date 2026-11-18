"""全局状态事件总线：把任意客户端引起的状态变更广播给所有在线客户端。

设计要点：
- 进程内单例，重启即清空（与 run 事件不同，这里只发“某物变了”的通知，不含数据本体）。
- 每个事件带全局递增 seq（id）。客户端断线重连带 after=<最后收到的 id>，从环形缓存补发。
- 环形缓存有上限；after 早于缓存最旧事件时返回 resync，客户端据此全量重拉。
- 事件是失效通知：客户端收到后自行重拉对应接口，因此天然幂等、可乱序、可重复。
"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque
from typing import Any

# 环形缓存容量：只存通知帧，极小；512 条足够覆盖正常断线窗口。
_RING_SIZE = 512


class GlobalEventBus:
    def __init__(self, ring_size: int = _RING_SIZE) -> None:
        self._lock = threading.RLock()
        self._seq = 0
        self._ring: deque[dict[str, Any]] = deque(maxlen=ring_size)
        self._subscribers: set[queue.Queue] = set()

    def last_id(self) -> int:
        with self._lock:
            return self._seq

    def publish(self, event_type: str, **payload: Any) -> dict[str, Any]:
        """发布一个状态变更通知，返回落下的事件（含 id/type/ts）。"""
        with self._lock:
            self._seq += 1
            event = {"id": self._seq, "type": event_type, "ts": time.time(), **payload}
            self._ring.append(event)
            subscribers = list(self._subscribers)
        for q in subscribers:
            q.put(event)
        return event

    def subscribe(self, after: int = 0) -> tuple[bool, list[dict[str, Any]], queue.Queue]:
        """建立订阅。

        返回 (needs_resync, replay_events, queue)：
        - needs_resync=True 表示 after 太旧（缓存有缺口），客户端应全量重拉；
        - replay_events 为缓存中 id > after 的事件，按序补发。
        先在锁内注册订阅再取补发，保证订阅建立与补发之间不丢事件。
        """
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._subscribers.add(q)
            if not self._ring:
                return False, [], q
            oldest_id = self._ring[0]["id"]
            needs_resync = after > 0 and after < oldest_id - 1
            replay = [e for e in self._ring if e["id"] > after]
            return needs_resync, replay, q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)


# 全局单例，与 BackendApp 生命周期解耦（纯内存，重启自然消失）。
bus = GlobalEventBus()
