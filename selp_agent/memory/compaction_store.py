"""Store Markdown checkpoints and user replay with their exact conversation boundaries."""
from __future__ import annotations

import json
import re
import time

from ..ids import new_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS context_checkpoints (
 id TEXT PRIMARY KEY,
 session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 sub_session_id TEXT REFERENCES sub_sessions(id) ON DELETE CASCADE,
 run_id TEXT,
 parent_tool_call_id TEXT,
 anchor_message_id INTEGER NOT NULL,
 base_compaction_id TEXT,
 source_from_message_id INTEGER NOT NULL,
 source_until_message_id INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('running','completed','failed','stopped')),
 summary_text TEXT,
 user_messages TEXT NOT NULL DEFAULT '[]',
 before_tokens INTEGER,
 after_tokens INTEGER,
 model_id TEXT,
 error TEXT,
 started_at REAL NOT NULL,
 finished_at REAL,
 CHECK(source_from_message_id <= source_until_message_id),
 CHECK(status != 'completed' OR (length(summary_text)>0 AND summary_text IS NOT NULL AND finished_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_checkpoint_session ON context_checkpoints(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_checkpoint_sub ON context_checkpoints(sub_session_id, started_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_checkpoint_running_main ON context_checkpoints(session_id)
 WHERE status='running' AND sub_session_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_checkpoint_running_sub ON context_checkpoints(sub_session_id)
 WHERE status='running' AND sub_session_id IS NOT NULL;
"""


def remap_message_refs(text: str, id_map: dict[int, int]) -> str:
    """Only rewrite explicit local citations, never arbitrary numbers in user data."""
    return re.sub(r"\[id=(\d{1,19})\]",
                  lambda m: f"[id={id_map.get(int(m[1]), m[1])}]", text)


class CompactionStore:
    def __init__(self, db):
        self.db = db
        with db._lock:
            db._conn.executescript(SCHEMA)
            for table in ("sessions", "sub_sessions"):
                columns = {r[1] for r in db._conn.execute(f"PRAGMA table_info({table})")}
                if "active_compaction_id" not in columns:
                    db._conn.execute(f"ALTER TABLE {table} ADD COLUMN active_compaction_id TEXT")
            db._conn.execute("UPDATE context_checkpoints SET status='stopped',finished_at=? WHERE status='running'", (time.time(),))
            db._conn.commit()

    def active(self, session_id, sub_session_id=None):
        table, owner = ("sub_sessions", sub_session_id) if sub_session_id else ("sessions", session_id)
        row = self.db.fetchone(f"""SELECT c.* FROM {table} s JOIN context_checkpoints c ON c.id=s.active_compaction_id
            WHERE s.id=? AND c.session_id=? AND c.sub_session_id IS ? AND c.status='completed'""", (owner, session_id, sub_session_id))
        return dict(row) if row else None

    def summary_record(self, row):
        if not row:
            return None
        return {**dict(row), "user_messages": json.loads(row["user_messages"]), "created_at": row["started_at"]}

    def current_summary(self, session_id, sub_session_id=None):
        return self.summary_record(self.active(session_id, sub_session_id))

    def get_latest_summary(self, session_id):
        return self.current_summary(session_id)

    def get_summary_for_boundary(self, session_id, until_message_id):
        return self.summary_record(self.db.fetchone("""SELECT c.* FROM context_checkpoints c
            JOIN messages m ON m.session_id=c.session_id AND m.id=?
            WHERE c.session_id=? AND c.sub_session_id IS NULL AND c.status='completed'
            AND c.source_until_message_id<=m.id AND c.anchor_message_id<=m.id AND c.finished_at<=m.created_at
            ORDER BY c.finished_at DESC,c.rowid DESC LIMIT 1""", (until_message_id, session_id)))

    def begin(self, session_id, sub_session_id, first, last, anchor, model, run_id=None, parent_tool_call_id=None, *, base_id, before_tokens):
        cid = new_id()
        with self.db.transaction() as conn:
            if (self.active(session_id, sub_session_id) or {}).get("id") != base_id:
                raise ValueError("交接的基础版本已变化，请重新读取")
            if sub_session_id and not conn.execute("SELECT 1 FROM sub_sessions WHERE id=? AND parent_session_id=?", (sub_session_id, session_id)).fetchone():
                raise ValueError("子会话不属于该主会话")
            conn.execute("""INSERT INTO context_checkpoints(id,session_id,sub_session_id,run_id,parent_tool_call_id,
                anchor_message_id,base_compaction_id,source_from_message_id,source_until_message_id,status,model_id,started_at,before_tokens)
                VALUES (?,?,?,?,?,?,?,?,?,'running',?,?,?)""", (cid,session_id,sub_session_id,run_id,parent_tool_call_id,
                anchor,base_id,first,last,model,time.time(),before_tokens))
            self.publish(conn, cid)
        self.db.sync.notify()
        return cid

    def describe(self, row):
        # Large text is fetched on demand, never repeated in timeline sync events.
        return {k: row[k] for k in row.keys() if k not in {"summary_text", "user_messages"}}

    def publish(self, conn, cid):
        row = conn.execute("SELECT * FROM context_checkpoints WHERE id=?", (cid,)).fetchone()
        if row:
            self.db.sync.append(conn, row["session_id"], {"type": "compaction.upsert", "compaction": self.describe(row)})

    def finish(self, cid, status, *, summary=None, user_messages=None, error=None):
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM context_checkpoints WHERE id=?", (cid,)).fetchone()
            if not row or row["status"] != "running":
                return
            conn.execute("""UPDATE context_checkpoints SET status=?,summary_text=?,user_messages=?,error=?,
                          finished_at=? WHERE id=?""",
                         (status, summary, json.dumps(user_messages or [], ensure_ascii=False), error, time.time(), cid))
            if status == "completed":
                active = self.active(row["session_id"], row["sub_session_id"])
                if (active or {}).get("id") != row["base_compaction_id"]:
                    raise ValueError("交接的基础版本已变化，未提交")
                table, owner = ("sub_sessions", row["sub_session_id"]) if row["sub_session_id"] else ("sessions", row["session_id"])
                conn.execute(f"UPDATE {table} SET active_compaction_id=? WHERE id=?", (cid,owner))
                if not row["sub_session_id"]:
                    # The previous request measured the context before this checkpoint.
                    # Keeping it would trigger compaction again before the next request.
                    conn.execute("DELETE FROM session_usage WHERE session_id=?", (owner,))
                    conn.execute("UPDATE sessions SET context_tokens=NULL,context_tokens_estimated=1 WHERE id=?", (owner,))
            self.publish(conn, cid)
        self.db.sync.notify()

    def list(self, session_id):
        return [self.describe(r) for r in self.db.fetchall("SELECT * FROM context_checkpoints WHERE session_id=? ORDER BY started_at,id", (session_id,))]

    def record_after_tokens(self, cid, tokens):
        with self.db.transaction() as conn:
            conn.execute("UPDATE context_checkpoints SET after_tokens=? WHERE id=?", (tokens, cid))
            self.publish(conn, cid)
        self.db.sync.notify()

    def clone_for_fork(self, conn, old_root, new_root, id_map, run_map, old_sub=None, new_sub=None, *, published_before, sub_map):
        """Copy only checkpoints already visible at the fork, remap local message references."""
        if not id_map:
            return
        limit = max(id_map)
        rows = conn.execute("""SELECT * FROM context_checkpoints WHERE session_id=? AND sub_session_id IS ?
            AND status='completed' AND anchor_message_id<=? AND source_until_message_id<=?
            AND finished_at<=? ORDER BY finished_at,rowid""",
            (old_root, old_sub, limit, limit, published_before)).fetchall()
        latest = None
        for row in rows:
            summary = row["summary_text"].replace(old_root, new_root)
            for old, new in sub_map.items():
                summary = summary.replace(old, new)
            summary = remap_message_refs(summary, id_map)
            replay = json.loads(row["user_messages"])
            for message in replay:
                message["id"] = id_map[message["id"]]
            cid = new_id()
            conn.execute("""INSERT INTO context_checkpoints(id,session_id,sub_session_id,run_id,parent_tool_call_id,
                base_compaction_id,anchor_message_id,source_from_message_id,source_until_message_id,status,
                summary_text,user_messages,before_tokens,after_tokens,model_id,started_at,finished_at)
                VALUES (?,?,?,?,?,?,?,?,?,'completed',?,?,?,?,?,?,?)""",
                (cid, new_root, new_sub, run_map.get(row["run_id"]), row["parent_tool_call_id"],
                 latest, id_map[row["anchor_message_id"]],
                 id_map[row["source_from_message_id"]], id_map[row["source_until_message_id"]],
                 summary, json.dumps(replay, ensure_ascii=False), row["before_tokens"], row["after_tokens"],
                 row["model_id"], row["started_at"], row["finished_at"]))
            latest = cid
        if latest:
            table, owner = ("sub_sessions",new_sub) if new_sub else ("sessions",new_root)
            conn.execute(f"UPDATE {table} SET active_compaction_id=? WHERE id=?", (latest,owner))

    def rewind(self, conn, session_id, before_message_id, sub_session_id=None):
        conn.execute("""DELETE FROM context_checkpoints WHERE session_id=? AND sub_session_id IS ?
            AND (anchor_message_id>=? OR source_until_message_id>=?)""",
            (session_id,sub_session_id,before_message_id,before_message_id))
        row = conn.execute("""SELECT * FROM context_checkpoints WHERE session_id=? AND sub_session_id IS ?
            AND status='completed' ORDER BY finished_at DESC,rowid DESC LIMIT 1""", (session_id,sub_session_id)).fetchone()
        table, owner = ("sub_sessions",sub_session_id) if sub_session_id else ("sessions",session_id)
        conn.execute(f"UPDATE {table} SET active_compaction_id=? WHERE id=?", (row["id"] if row else None,owner))
