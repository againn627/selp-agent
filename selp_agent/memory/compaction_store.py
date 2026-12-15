"""One handoff ledger for main and child conversations; contents live in CAS files."""
from __future__ import annotations

import json
import re
import time

from ..ids import new_id
from .context_files import ContextFiles

SCHEMA = """
CREATE TABLE IF NOT EXISTS context_compactions (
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
 context_version_hash TEXT,
 model_id TEXT,
 error TEXT,
 started_at REAL NOT NULL,
 finished_at REAL,
 CHECK(source_from_message_id <= source_until_message_id),
 CHECK(status != 'completed' OR (context_version_hash IS NOT NULL AND finished_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_compact_session ON context_compactions(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_compact_sub ON context_compactions(sub_session_id, started_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_compact_running_main ON context_compactions(session_id)
 WHERE status='running' AND sub_session_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_compact_running_sub ON context_compactions(sub_session_id)
 WHERE status='running' AND sub_session_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS context_compaction_messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 compaction_id TEXT NOT NULL REFERENCES context_compactions(id) ON DELETE CASCADE,
 seq INTEGER NOT NULL,
 role TEXT NOT NULL,
 kind TEXT NOT NULL,
 content TEXT NOT NULL DEFAULT '',
 tool_name TEXT,
 tool_args_json TEXT,
 tool_call_id TEXT,
 code TEXT NOT NULL DEFAULT 'OK',
 attachments_json TEXT NOT NULL DEFAULT '[]',
 loading INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL,
 UNIQUE(compaction_id, seq)
);
"""


def remap_message_refs(text: str, id_map: dict[int, int]) -> str:
    """Only rewrite explicit local citations, never arbitrary numbers in user data."""
    return re.sub(r"\[id=(\d{1,19})\]",
                  lambda m: f"[id={id_map.get(int(m[1]), m[1])}]", text)


class CompactionStore:
    def __init__(self, db):
        self.db = db
        self.files = ContextFiles(db.data_dir)
        with db._lock:
            db._conn.executescript(SCHEMA)
            for table in ("sessions", "sub_sessions"):
                columns = {r[1] for r in db._conn.execute(f"PRAGMA table_info({table})")}
                if "active_compaction_id" not in columns:
                    db._conn.execute(f"ALTER TABLE {table} ADD COLUMN active_compaction_id TEXT")
            db._conn.execute("UPDATE context_compactions SET status='stopped',finished_at=? WHERE status='running'", (time.time(),))
            db._conn.execute("UPDATE context_compaction_messages SET loading=0 WHERE loading=1")
            db._conn.commit()

    def active(self, session_id, sub_session_id=None):
        table, owner = ("sub_sessions", sub_session_id) if sub_session_id else ("sessions", session_id)
        row = self.db.fetchone(f"""SELECT c.* FROM {table} s JOIN context_compactions c ON c.id=s.active_compaction_id
            WHERE s.id=? AND c.session_id=? AND c.sub_session_id IS ? AND c.status='completed'""", (owner, session_id, sub_session_id))
        return dict(row) if row else None

    def summary_record(self, row):
        if not row:
            return None
        manifest = self.files.manifest(row["context_version_hash"])
        return {**dict(row), "summary_text": self.files.get(manifest["summary.md"]).decode("utf-8"),
                "document_count": len(manifest) - 1, "created_at": row["started_at"]}

    def current_summary(self, session_id, sub_session_id=None):
        return self.summary_record(self.active(session_id, sub_session_id))

    def get_latest_summary(self, session_id):
        return self.current_summary(session_id)

    def get_summary_for_boundary(self, session_id, until_message_id):
        return self.summary_record(self.db.fetchone("""SELECT c.* FROM context_compactions c
            JOIN messages m ON m.session_id=c.session_id AND m.id=?
            WHERE c.session_id=? AND c.sub_session_id IS NULL AND c.status='completed'
            AND c.source_until_message_id<=m.id AND c.anchor_message_id<=m.id AND c.finished_at<=m.created_at
            ORDER BY c.finished_at DESC,c.rowid DESC LIMIT 1""", (until_message_id, session_id)))

    def begin(self, session_id, sub_session_id, first, last, anchor, model, run_id=None, parent_tool_call_id=None, *, base_id):
        cid = new_id()
        with self.db.transaction() as conn:
            if (self.active(session_id, sub_session_id) or {}).get("id") != base_id:
                raise ValueError("交接的基础版本已变化，请重新读取")
            if sub_session_id and not conn.execute("SELECT 1 FROM sub_sessions WHERE id=? AND parent_session_id=?", (sub_session_id, session_id)).fetchone():
                raise ValueError("子会话不属于该主会话")
            conn.execute("""INSERT INTO context_compactions(id,session_id,sub_session_id,run_id,parent_tool_call_id,
                anchor_message_id,base_compaction_id,source_from_message_id,source_until_message_id,status,model_id,started_at)
                VALUES (?,?,?,?,?,?,?,?,?,'running',?,?)""", (cid,session_id,sub_session_id,run_id,parent_tool_call_id,
                anchor,base_id,first,last,model,time.time()))
            self.publish(conn, cid)
        self.db.sync.notify()
        return cid

    def describe(self, row):
        from ..tools.status import derive_status, STATUS_ERROR
        counts = self.db.fetchall("""SELECT kind,code,COUNT(*) AS count FROM context_compaction_messages
            WHERE compaction_id=? AND kind IN ('thinking','tool_call','tool_result') GROUP BY kind,code""", (row["id"],))
        return {**dict(row),
                "step_count": sum(item["count"] for item in counts if item["kind"] in {"thinking", "tool_call"}),
                "tool_failures": sum(item["count"] for item in counts
                                     if item["kind"] == "tool_result" and derive_status(item["code"] or "OK") == STATUS_ERROR),
                "summary_path": (self.files.directory(row["session_id"], row["sub_session_id"]) / "summary.md").as_posix()}

    def publish(self, conn, cid):
        row = conn.execute("SELECT * FROM context_compactions WHERE id=?", (cid,)).fetchone()
        if row:
            self.db.sync.append(conn, row["session_id"], {"type": "compaction.upsert", "compaction": self.describe(row)})

    def add_message(self, cid, role, kind, content, **kwargs):
        with self.db.transaction() as conn:
            seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM context_compaction_messages WHERE compaction_id=?", (cid,)).fetchone()[0]
            cur = conn.execute("""INSERT INTO context_compaction_messages(compaction_id,seq,role,kind,content,
                tool_name,tool_args_json,tool_call_id,code,attachments_json,loading,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cid,seq,role,kind,content,kwargs.get("tool_name"),json.dumps(kwargs.get("tool_args"),ensure_ascii=False),
                 kwargs.get("tool_call_id"),kwargs.get("code","OK"),json.dumps(kwargs.get("attachments") or [],ensure_ascii=False),
                 int(kwargs.get("loading",False)),time.time()))
            self.publish(conn, cid)
        self.db.sync.notify()
        return cur.lastrowid

    def finish(self, cid, status, version=None, error=None):
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM context_compactions WHERE id=?", (cid,)).fetchone()
            if not row or row["status"] != "running":
                return
            conn.execute("UPDATE context_compactions SET status=?,context_version_hash=?,error=?,finished_at=? WHERE id=?",
                         (status,version,error,time.time(),cid))
            if status == "completed":
                active = self.active(row["session_id"], row["sub_session_id"])
                if (active or {}).get("id") != row["base_compaction_id"]:
                    raise ValueError("交接的基础版本已变化，未提交")
                self.files.restore(version, self.files.directory(row["session_id"], row["sub_session_id"]))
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
        return [self.describe(r) for r in self.db.fetchall("SELECT * FROM context_compactions WHERE session_id=? ORDER BY started_at,id", (session_id,))]

    def messages(self, cid):
        rows = self.db.fetchall("SELECT * FROM context_compaction_messages WHERE compaction_id=? ORDER BY seq", (cid,))
        return [{**dict(r), "tool_args": json.loads(r["tool_args_json"] or "null"), "attachments": json.loads(r["attachments_json"])} for r in rows]

    def clone_for_fork(self, conn, old_root, new_root, id_map, run_map, old_sub=None, new_sub=None, *, published_before, sub_map):
        """Copy only checkpoints already visible at the fork, remap local document paths."""
        if not id_map:
            return
        limit = max(id_map)
        new_dir = self.files.directory(new_root, new_sub)
        rows = conn.execute("""SELECT * FROM context_compactions WHERE session_id=? AND sub_session_id IS ?
            AND status='completed' AND anchor_message_id<=? AND source_until_message_id<=?
            AND finished_at<=? ORDER BY finished_at,rowid""",
            (old_root, old_sub, limit, limit, published_before)).fetchall()
        latest = None
        for row in rows:
            docs = self.files.documents(row["context_version_hash"])
            for path, text in docs.items():
                # Generated IDs also occur in local context and tool result paths.
                text = text.replace(old_root, new_root)
                for old, new in sub_map.items():
                    text = text.replace(old, new)
                docs[path] = remap_message_refs(text, id_map)
            version = self.files.save_manifest(docs)
            cid = new_id()
            conn.execute("""INSERT INTO context_compactions(id,session_id,sub_session_id,run_id,parent_tool_call_id,
                base_compaction_id,anchor_message_id,source_from_message_id,source_until_message_id,status,
                context_version_hash,model_id,started_at,finished_at)
                VALUES (?,?,?,?,?,?,?,?,?,'completed',?,?,?,?)""",
                (cid, new_root, new_sub, run_map.get(row["run_id"]), row["parent_tool_call_id"],
                 latest[0] if latest else None, id_map[row["anchor_message_id"]],
                 id_map[row["source_from_message_id"]], id_map[row["source_until_message_id"]],
                 version, row["model_id"], row["started_at"], row["finished_at"]))
            conn.execute("""INSERT INTO context_compaction_messages(compaction_id,seq,role,kind,content,tool_name,
                tool_args_json,tool_call_id,code,attachments_json,loading,created_at)
                SELECT ?,seq,role,kind,content,tool_name,tool_args_json,tool_call_id,code,attachments_json,0,created_at
                FROM context_compaction_messages WHERE compaction_id=?""", (cid,row["id"]))
            latest = (cid,version)
        if latest:
            table, owner = ("sub_sessions",new_sub) if new_sub else ("sessions",new_root)
            conn.execute(f"UPDATE {table} SET active_compaction_id=? WHERE id=?", (latest[0],owner))
            self.files.restore(latest[1],new_dir)

    def rewind(self, conn, session_id, before_message_id, sub_session_id=None):
        conn.execute("""DELETE FROM context_compactions WHERE session_id=? AND sub_session_id IS ?
            AND (anchor_message_id>=? OR source_until_message_id>=?)""",
            (session_id,sub_session_id,before_message_id,before_message_id))
        row = conn.execute("""SELECT * FROM context_compactions WHERE session_id=? AND sub_session_id IS ?
            AND status='completed' ORDER BY finished_at DESC,rowid DESC LIMIT 1""", (session_id,sub_session_id)).fetchone()
        table, owner = ("sub_sessions",sub_session_id) if sub_session_id else ("sessions",session_id)
        conn.execute(f"UPDATE {table} SET active_compaction_id=? WHERE id=?", (row["id"] if row else None,owner))
        self.files.restore(row["context_version_hash"] if row else None,
                           self.files.directory(session_id, sub_session_id))
