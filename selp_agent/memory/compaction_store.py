"""One handoff ledger for main and child conversations; contents live in CAS files."""
from __future__ import annotations

import json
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
        self._move_existing_summaries()

    def _move_existing_summaries(self):
        """Preserve existing handoffs before retiring the old table, never resummarize history."""
        if not self.db.fetchone("SELECT name FROM sqlite_master WHERE type='table' AND name='session_summaries'"):
            return
        with self.db.transaction() as conn:
            for row in conn.execute("SELECT * FROM session_summaries ORDER BY source_until_message_id,id").fetchall():
                content = row["summary_text"] or ""
                if not content.strip() or not row["source_until_message_id"]:
                    continue
                content_hash = self.files.put(content.encode("utf-8"))
                version = self.files.put(json.dumps({"summary.md": content_hash}, sort_keys=True, separators=(",", ":")).encode())
                boundary = row["source_until_message_id"]
                first = conn.execute("SELECT MIN(id) FROM messages WHERE session_id=? AND id<=?", (row["session_id"],boundary)).fetchone()[0]
                if first is None:
                    continue
                cid = new_id()
                conn.execute("""INSERT INTO context_compactions(id,session_id,anchor_message_id,source_from_message_id,
                    source_until_message_id,status,context_version_hash,started_at,finished_at)
                    VALUES (?,?,?,?,?,'completed',?,?,?)""",
                    (cid, row["session_id"], boundary, first, boundary, version, row["created_at"], row["created_at"]))
                conn.execute("UPDATE sessions SET active_compaction_id=? WHERE id=?", (cid, row["session_id"]))
                if self.files.summary(version) != content:
                    raise RuntimeError("旧摘要内容迁移校验失败，保留原摘要表")
            conn.execute("DROP TABLE session_summaries")

    def active(self, session_id, sub_session_id=None):
        table, owner = ("sub_sessions", sub_session_id) if sub_session_id else ("sessions", session_id)
        row = self.db.fetchone(f"""SELECT c.* FROM {table} s JOIN context_compactions c ON c.id=s.active_compaction_id
            WHERE s.id=? AND c.session_id=? AND c.sub_session_id IS ? AND c.status='completed'""", (owner, session_id, sub_session_id))
        return dict(row) if row else None

    def summary_record(self, row):
        if not row:
            return None
        return {**dict(row), "summary_text": self.files.summary(row["context_version_hash"]), "created_at": row["started_at"]}

    def current_summary(self, session_id, sub_session_id=None):
        row = self.active(session_id, sub_session_id)
        result = self.summary_record(row)
        if not row:
            return None
        directory = self.files.directory(session_id, sub_session_id)
        path = directory / "summary.md"
        if not path.is_file():
            self.files.restore(row["context_version_hash"], directory)
        # A failed handoff may have left partial direct edits: its old checkpoint
        # remains effective until a subsequent successful handoff. Ordinary edits
        # outside that interval are read from the working file, not another DB copy.
        pending = self.db.fetchone("""SELECT 1 FROM context_compactions WHERE session_id=? AND sub_session_id IS ?
            AND started_at>? AND status!='completed' LIMIT 1""", (session_id,sub_session_id,row["started_at"]))
        if not pending:
            from .context_files import character_count, SUMMARY_HARD_CHARS
            text = path.read_text(encoding="utf-8")
            if text.strip() and character_count(text) <= SUMMARY_HARD_CHARS:
                result["summary_text"] = text
        return result

    def get_latest_summary(self, session_id):
        return self.current_summary(session_id)

    def get_summary_for_boundary(self, session_id, until_message_id):
        return self.summary_record(self.db.fetchone("""SELECT * FROM context_compactions WHERE session_id=?
            AND sub_session_id IS NULL AND status='completed' AND source_until_message_id<=?
            ORDER BY source_until_message_id DESC, started_at DESC LIMIT 1""", (session_id, until_message_id)))

    def begin(self, session_id, sub_session_id, first, last, anchor, model, run_id=None, parent_tool_call_id=None):
        cid = new_id()
        base = self.active(session_id, sub_session_id)
        with self.db.transaction() as conn:
            if sub_session_id and not conn.execute("SELECT 1 FROM sub_sessions WHERE id=? AND parent_session_id=?", (sub_session_id, session_id)).fetchone():
                raise ValueError("子会话不属于该主会话")
            conn.execute("""INSERT INTO context_compactions(id,session_id,sub_session_id,run_id,parent_tool_call_id,
                anchor_message_id,base_compaction_id,source_from_message_id,source_until_message_id,status,model_id,started_at)
                VALUES (?,?,?,?,?,?,?,?,?,'running',?,?)""", (cid,session_id,sub_session_id,run_id,parent_tool_call_id,
                anchor,base["id"] if base else None,first,last,model,time.time()))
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

    def clone_for_fork(self, conn, old_root, new_root, id_map, run_map, old_sub=None, new_sub=None, published_before=None):
        """Copy only checkpoints already visible at the fork, remap local document paths."""
        if not id_map:
            return
        limit = max(id_map)
        old_dir = self.files.directory(old_root, old_sub)
        new_dir = self.files.directory(new_root, new_sub)
        rows = conn.execute("""SELECT * FROM context_compactions WHERE session_id=? AND sub_session_id IS ?
            AND status='completed' AND anchor_message_id<=? AND source_until_message_id<=?
            AND (? IS NULL OR finished_at<=?) ORDER BY started_at,id""", (old_root,old_sub,limit,limit,published_before,published_before)).fetchall()
        latest = None
        for row in rows:
            manifest = self.files.manifest(row["context_version_hash"])
            rewritten = {}
            for path, digest in manifest.items():
                text = self.files.get(digest).decode("utf-8").replace(str(old_dir), str(new_dir)).replace(old_dir.as_posix(), new_dir.as_posix())
                rewritten[path] = self.files.put(text.encode("utf-8"))
            version = self.files.put(json.dumps(rewritten,ensure_ascii=False,sort_keys=True,separators=(",", ":")).encode())
            cid = new_id()
            conn.execute("""INSERT INTO context_compactions(id,session_id,sub_session_id,run_id,parent_tool_call_id,
                anchor_message_id,source_from_message_id,source_until_message_id,status,context_version_hash,model_id,started_at,finished_at)
                VALUES (?,?,?,?,?,?,?,?,'completed',?,?,?,?)""",
                (cid,new_root,new_sub,run_map.get(row["run_id"]),row["parent_tool_call_id"],id_map[row["anchor_message_id"]],
                 min(new for old,new in id_map.items() if row["source_from_message_id"] <= old <= row["source_until_message_id"]),id_map[row["source_until_message_id"]],version,row["model_id"],row["started_at"],row["finished_at"]))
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
            AND status='completed' ORDER BY source_until_message_id DESC,started_at DESC LIMIT 1""", (session_id,sub_session_id)).fetchone()
        table, owner = ("sub_sessions",sub_session_id) if sub_session_id else ("sessions",session_id)
        conn.execute(f"UPDATE {table} SET active_compaction_id=? WHERE id=?", (row["id"] if row else None,owner))
        directory = self.files.directory(session_id,sub_session_id)
        if row:
            self.files.restore(row["context_version_hash"],directory)
        elif directory.exists():
            # The directory is exclusively owned by this context; leave non-documents alone.
            for path in directory.rglob("*.md"):
                if not path.is_symlink() and path.resolve().is_relative_to(directory.resolve()):
                    path.unlink()
