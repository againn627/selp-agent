"""Stable text message identities, with immediate first chunk and 20ms write batching."""
from __future__ import annotations

import json
import threading
import time


class LiveMessages:
    def __init__(self, memory, sub=False):
        self.memory = memory
        self.store = memory.store
        self.sub = sub
        self.table = "sub_messages" if sub else "messages"
        self.slots = {}
        self.pending = {}
        self.timer = None
        self.lock = threading.RLock()
        self.write_lock = threading.RLock()
        self.last_flush = 0.0

    def callbacks(self, session_id, callbacks):
        cb = dict(callbacks)
        for prefix, kind in (("thinking", "thinking"), ("text", "assistant")):
            for action in ("start", "delta", "end"):
                key = f"{prefix}_{action}"
                old = cb.get(key)
                def wrapped(*args, kind=kind, action=action, old=old):
                    if action == "start":
                        self.start(session_id, kind)
                    elif action == "delta":
                        self.delta(session_id, kind, args[0])
                    else:
                        self.end(kind)
                    if old:
                        old(*args)
                cb[key] = wrapped
        return cb

    def start(self, session_id, kind):
        self.end(kind)
        if self.sub:
            mid = self.memory._insert_message(session_id, "assistant", kind, "", loading=True)
        else:
            mid = self.memory._insert_message(session_id=session_id, role="assistant", kind=kind, content="", loading=True)
        with self.lock:
            self.slots[kind] = mid
            self.last_flush = 0.0

    def delta(self, session_id, kind, text):
        if kind not in self.slots:
            self.start(session_id, kind)
        with self.lock:
            mid = self.slots[kind]
            self.pending[mid] = self.pending.get(mid, "") + text
            if self.timer is None:
                self.timer = threading.Timer(max(0, .020 - (time.monotonic() - self.last_flush)), self.flush)
                self.timer.daemon = True
                self.timer.start()

    def _publish(self, conn, mid):
        if self.sub:
            self.store.sync.sub_message(conn, mid)
        else:
            self.store.sync.message(conn, mid)

    def flush(self):
        # Model callbacks only enqueue text; disk IO runs on a timer. A separate
        # write lock preserves order and lets finalization drain outstanding writes.
        with self.write_lock:
            with self.lock:
                if self.timer:
                    self.timer.cancel()
                    self.timer = None
                pending, self.pending = self.pending, {}
                self.last_flush = time.monotonic()
            if not pending:
                return
            with self.store.transaction() as conn:
                for mid, text in pending.items():
                    row = conn.execute(f"SELECT * FROM {self.table} WHERE id = ?", (mid,)).fetchone()
                    if row is None:
                        continue
                    conn.execute(f"UPDATE {self.table} SET content = content || ? WHERE id = ?", (text, mid))
                    sid = row["sub_session_id"] if self.sub else row["session_id"]
                    if self.sub:
                        parent = conn.execute("SELECT parent_session_id FROM sub_sessions WHERE id = ?", (sid,)).fetchone()
                        sid = parent[0]
                    self.store.sync.append(conn, sid, {
                        "type": "message.delta", "message_id": mid, "text": text,
                        "sub_session_id": row["sub_session_id"] if self.sub else None,
                    })
            self.store.sync.notify()

    def end(self, kind):
        with self.write_lock:
            self.flush()
            mid = self.slots.get(kind)
            if mid:
                with self.store.transaction() as conn:
                    conn.execute(f"UPDATE {self.table} SET loading = 0 WHERE id = ?", (mid,))
                    self._publish(conn, mid)
                self.store.sync.notify()

    def final(self, kind, content, event_ids=None):
        with self.write_lock:
            mid = self.slots.get(kind)
            if not mid:
                return None
            self.flush()
            with self.store.transaction() as conn:
                conn.execute(f"UPDATE {self.table} SET content = ?, loading = 0 WHERE id = ?", (content, mid))
                if not self.sub and event_ids is not None:
                    conn.execute("UPDATE messages SET event_ids = ? WHERE id = ?", (json.dumps(event_ids), mid))
                self._publish(conn, mid)
            self.store.sync.notify()
            return mid

    def close(self):
        for kind in list(self.slots):
            self.end(kind)
