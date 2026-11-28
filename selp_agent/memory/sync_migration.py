"""One-time conversion of pre-sync databases, run by the upgrading application.

Message ids/content and non-chat data are preserved. Original attempt reports and
usage rows remain in run_attempts; a SQLite online backup precedes all changes.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from bisect import bisect_left, bisect_right
from pathlib import Path
from contextlib import closing


ATTEMPT_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_attempts (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    attempt_no INTEGER NOT NULL,
    model_id TEXT, status TEXT NOT NULL, error TEXT,
    started_at REAL NOT NULL, finished_at REAL,
    changes_summary_json TEXT, changes_details_json TEXT,
    changes_partial INTEGER NOT NULL DEFAULT 0,
    usage_json TEXT,
    PRIMARY KEY(run_id, attempt_no)
);
"""


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _status(value):
    return value if value in {"completed", "error", "cancelled"} else "cancelled"


def _prepare_usage(conn):
    columns = _columns(conn, "usage_records")
    if not columns or {"scene", "owner_key"}.issubset(columns):
        return
    # Old run_id UNIQUE must become (scene, owner_key) UNIQUE before rebinding.
    # Keep every original row/id/date; never collapse cross-day execution bills.
    info = conn.execute("PRAGMA table_info(usage_records)").fetchall()
    definitions = []
    for col in info:
        name, kind = col[1], col[2].upper()
        kind = {"INT": "INTEGER", "NUM": "NUMERIC"}.get(kind, kind)
        if kind not in {"INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC", ""}:
            raise RuntimeError("无法识别旧用量表字段类型，未迁移")
        quoted = '"' + name.replace('"', '""') + '"'
        definition = quoted + ' ' + kind
        if name == "id":
            definition += " PRIMARY KEY"
        elif col[4] is not None:
            definition += " DEFAULT " + col[4]
        definitions.append(definition)
    definitions.extend(["scene TEXT NOT NULL DEFAULT 'chat'", "owner_key TEXT NOT NULL", "UNIQUE(scene, owner_key)"])
    names = ','.join('"' + col[1].replace('"', '""') + '"' for col in info)
    conn.execute("CREATE TABLE usage_records_sync_new (" + ','.join(definitions) + ")")
    conn.execute(f"INSERT INTO usage_records_sync_new ({names}, scene, owner_key) SELECT {names}, 'chat', run_id FROM usage_records")
    conn.execute("DROP TABLE usage_records")
    conn.execute("ALTER TABLE usage_records_sync_new RENAME TO usage_records")


def _rebind_usage(conn, old_ids, canonical):
    if _columns(conn, "usage_records"):
        marks = ",".join("?" for _ in old_ids)
        conn.execute(f"UPDATE usage_records SET run_id=? WHERE run_id IN ({marks})", (canonical, *old_ids))


def migrate_session_sync(conn: sqlite3.Connection, path: Path) -> Path:
    """Called only for an existing messages table without attempt_no."""
    backup = path.with_name(f"{path.stem}.before-session-sync-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.db")
    with closing(sqlite3.connect(str(backup))) as target:
        conn.backup(target)
        if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("升级前数据库备份校验失败，未进行迁移")
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table, definitions in (
            ("messages", {"run_id": "TEXT", "attempt_no": "INTEGER NOT NULL DEFAULT 1", "loading": "INTEGER NOT NULL DEFAULT 0", "client_request_id": "TEXT"}),
            ("runs", {"attempt_no": "INTEGER NOT NULL DEFAULT 1"}),
            ("sub_messages", {"loading": "INTEGER NOT NULL DEFAULT 0"}),
        ):
            present = _columns(conn, table)
            for name, definition in definitions.items():
                if name not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        conn.execute(ATTEMPT_SCHEMA)
        _prepare_usage(conn)
        change_table = bool(_columns(conn, "run_changes"))
        usage_table = bool(_columns(conn, "usage_records"))
        for session in conn.execute("SELECT id, project_id FROM sessions").fetchall():
            sid = session["id"]
            messages = [dict(row) for row in conn.execute(
                "SELECT id, role, kind, created_at, run_id, content FROM messages WHERE session_id=? ORDER BY id", (sid,))]
            old_runs = [dict(row) for row in conn.execute("SELECT * FROM runs WHERE session_id=? ORDER BY started_at, id", (sid,))]
            groups = []
            for message in messages:
                if not groups or (message["role"] == "user" and message["kind"] == "user"):
                    groups.append({"messages": [], "runs": []})
                groups[-1]["messages"].append(message)
            starts = [group["messages"][0]["created_at"] for group in groups]
            owners = {message["run_id"]: index for index, group in enumerate(groups)
                      for message in group["messages"] if message["run_id"]}
            for run in old_runs:
                index = owners.get(run["id"])
                if index is None and groups:
                    following = bisect_left(starts, run["started_at"])
                    if following < len(groups) and starts[following] <= (run["finished_at"] or run["started_at"]):
                        index = following
                    else:
                        index = max(0, following - 1)
                    if run["started_at"] > groups[index]["messages"][-1]["created_at"]:
                        index = None
                if index is None:
                    # An execution without any messages still remains queryable.
                    conn.execute("UPDATE runs SET status=?, finished_at=COALESCE(finished_at, started_at) WHERE id=?", (_status(run["status"]), run["id"]))
                    conn.execute("INSERT INTO run_attempts(run_id,attempt_no,model_id,status,error,started_at,finished_at) VALUES (?,1,?,?,?,?,?)",
                                 (run["id"], run["model_id"], _status(run["status"]), run["error"], run["started_at"], run["finished_at"] or run["started_at"]))
                else:
                    groups[index]["runs"].append(run)
            for group in groups:
                items, attempts = group["messages"], group["runs"]
                candidates = {run["id"] for run in attempts}
                canonical = items[0]["run_id"] if items[0]["run_id"] in candidates else (
                    attempts[0]["id"] if attempts else uuid.uuid5(uuid.NAMESPACE_URL, f"selp:{sid}:{items[0]['id']}").hex)
                if not attempts:
                    last = items[-1]
                    attempts = [{"id": canonical, "model_id": None,
                                 "status": "error" if last["kind"] == "error" else "completed" if last["kind"] == "assistant" and last["content"] else "cancelled",
                                 "error": last["content"] if last["kind"] == "error" else None,
                                 "started_at": items[0]["created_at"], "finished_at": last["created_at"]}]
                    conn.execute("INSERT INTO runs(id,project_id,session_id,status,started_at,finished_at) VALUES (?,?,?,?,?,?)",
                                 (canonical, session["project_id"], sid, attempts[0]["status"], attempts[0]["started_at"], attempts[0]["finished_at"]))
                old_ids = [run["id"] for run in attempts]
                latest = attempts[-1]
                conn.execute("UPDATE runs SET attempt_no=?, model_id=?, status=?, error=?, started_at=?, finished_at=? WHERE id=?",
                             (len(attempts), latest["model_id"], _status(latest["status"]), latest["error"], latest["started_at"],
                              latest["finished_at"] or max(latest["started_at"], items[-1]["created_at"]), canonical))
                attempt_by_id = {run["id"]: i + 1 for i, run in enumerate(attempts)}
                times = [run["started_at"] for run in attempts]
                for message in items:
                    number = attempt_by_id.get(message["run_id"], max(1, bisect_right(times, message["created_at"])))
                    if message is items[0]:
                        number = 1
                    conn.execute("UPDATE messages SET run_id=?, attempt_no=? WHERE id=?", (canonical, number, message["id"]))
                reports = []
                for number, run in enumerate(attempts, 1):
                    report = conn.execute("SELECT * FROM run_changes WHERE run_id=?", (run["id"],)).fetchone() if change_table else None
                    usage = [dict(row) for row in conn.execute("SELECT * FROM usage_records WHERE run_id=?", (run["id"],))] if usage_table else []
                    conn.execute("""INSERT INTO run_attempts(run_id,attempt_no,model_id,status,error,started_at,finished_at,
                                 changes_summary_json,changes_details_json,changes_partial,usage_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                                 (canonical, number, run["model_id"], _status(run["status"]), run["error"], run["started_at"],
                                  run["finished_at"] or max(run["started_at"], items[-1]["created_at"]),
                                  report["summary_json"] if report else None, report["details_json"] if report else None,
                                  report["partial"] if report else 0, json.dumps(usage, ensure_ascii=False)))
                    if report:
                        reports.append(dict(report))
                if change_table:
                    conn.executemany("DELETE FROM run_changes WHERE run_id=?", [(rid,) for rid in old_ids])
                    if reports:
                        files = {}
                        for report in reports:
                            for item in json.loads(report["details_json"]):
                                files[item["path"]] = item
                        details = list(files.values())
                        if len(reports) > 1:
                            for item in details:
                                item["note"] = "；".join(filter(None, [item.get("note"), "历史重试：展示该文件最后一次差异，分次原记录已保留"]))
                        summary = [{key: item.get(key) for key in ("path", "status", "added", "deleted", "added_chars", "deleted_chars", "note")} for item in details]
                        conn.execute("INSERT INTO run_changes VALUES (?,?,?,?,?,?)", (canonical, sid, items[0]["id"], json.dumps(summary, ensure_ascii=False),
                                     json.dumps(details, ensure_ascii=False), int(len(reports) > 1 or any(r["partial"] for r in reports))))
                _rebind_usage(conn, old_ids, canonical)
                conn.executemany("DELETE FROM runs WHERE id=?", [(rid,) for rid in old_ids if rid != canonical])
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("迁移后关联校验失败，已回滚")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return backup
