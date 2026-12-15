"""Durable, ordered session changes. Mutations and their events share a transaction.

Subscribers only use notifications to wake up: SQLite is always the replay source.
No subscriber queue can lose content, and snapshots and cursors have one boundary.
"""
from __future__ import annotations

import json
import asyncio
import threading


class SessionSync:
    def __init__(self, store):
        self.store = store
        self._listeners = set()
        self._listeners_lock = threading.Lock()

    def append(self, conn, session_id: str, event: dict) -> dict:
        conn.execute("INSERT INTO session_sync_heads(session_id, seq) VALUES (?, 0) ON CONFLICT DO NOTHING", (session_id,))
        conn.execute("UPDATE session_sync_heads SET seq = seq + 1 WHERE session_id = ?", (session_id,))
        seq = conn.execute("SELECT seq FROM session_sync_heads WHERE session_id = ?", (session_id,)).fetchone()[0]
        event = {**event, "session_id": session_id, "seq": seq}
        conn.execute("INSERT INTO session_sync_events(session_id, seq, payload) VALUES (?, ?, ?)",
                     (session_id, seq, json.dumps(event, ensure_ascii=False)))
        # Bound replay storage; a client outside the window obtains a new snapshot.
        if seq % 256 == 0:
            conn.execute("DELETE FROM session_sync_events WHERE session_id = ? AND seq <= ?", (session_id, seq - 4096))
        return event

    def subscribe(self, loop):
        wake = asyncio.Event()
        with self._listeners_lock:
            self._listeners.add((loop, wake))
        return wake

    def unsubscribe(self, loop, wake):
        with self._listeners_lock:
            self._listeners.discard((loop, wake))

    def notify(self):
        # No blocking executor per SSE connection: rapid page switching cannot
        # leave sleeping worker threads behind and stall newly opened streams.
        with self._listeners_lock:
            listeners = list(self._listeners)
        for loop, wake in listeners:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                self.unsubscribe(loop, wake)

    def emit(self, session_id, event):
        with self.store.transaction() as conn:
            self.append(conn, session_id, event)
            signal = event.get("signal", {})
            kind = signal.get("type")
            if kind == "supplement_received":
                conn.execute("INSERT OR REPLACE INTO session_sync_state VALUES (?, ?, ?)", (session_id, "supplement:" + signal["id"], json.dumps(signal, ensure_ascii=False)))
            elif kind in ("supplement_applied", "supplement_rejected", "supplement_withdrawn"):
                conn.execute("DELETE FROM session_sync_state WHERE session_id=? AND key=?", (session_id, "supplement:" + signal["id"]))
            elif kind == "paused":
                conn.execute("INSERT OR REPLACE INTO session_sync_state VALUES (?, 'paused', ?)", (session_id, json.dumps(signal)))
            elif kind == "stopping":
                conn.execute("INSERT OR REPLACE INTO session_sync_state VALUES (?, 'stopping', ?)", (session_id, json.dumps(signal)))
        self.notify()

    def head(self, session_id):
        row = self.store.fetchone("SELECT seq FROM session_sync_heads WHERE session_id = ?", (session_id,))
        return int(row[0]) if row else 0

    def read(self, session_id, after):
        rows = self.store.fetchall("SELECT payload FROM session_sync_events WHERE session_id = ? AND seq > ? ORDER BY seq LIMIT 256", (session_id, after))
        return [json.loads(row[0]) for row in rows]

    def message(self, conn, message_id):
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        item = self.store.sessions._row_to_message(row)
        item.update(loading=bool(row["loading"]), attempt_no=row["attempt_no"], client_request_id=row["client_request_id"])
        if item.get("sub_session_id") and item.get("kind") == "tool_call":
            from .sub_manager import SubMemory
            sub = SubMemory(self.store).call_info(item["sub_session_id"], item.get("tool_call_id", ""))
            if sub:
                item.update(sub_agent_status=sub["status"], sub_agent_type=sub["agent_type"], sub_agent_name=sub["name"])
                item.update(sub_agent_after_id=sub["start_message_id"], sub_agent_until_id=sub["end_message_id"])
        if item.get("kind") == "tool_result" and len(item.get("content") or "") > 4000:
            item["content_chars"] = len(item["content"])
            item["content"] = item["content"][:4000]
        self.append(conn, row["session_id"], {"type": "message.upsert", "message": item})

    def sub_message(self, conn, message_id):
        from .sub_manager import SubMemory
        row = conn.execute("SELECT * FROM sub_messages WHERE id = ?", (message_id,)).fetchone()
        parent = conn.execute("SELECT parent_session_id FROM sub_sessions WHERE id = ?", (row["sub_session_id"],)).fetchone()
        if parent:
            self.append(conn, parent[0], {"type": "message.upsert", "message": SubMemory._row_to_message(row),
                                        "sub_session_id": row["sub_session_id"]})

    def run(self, conn, run_id):
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.append(conn, row["session_id"], {"type": "run.upsert", "run": dict(row)})
