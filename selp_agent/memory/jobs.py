"""Serialized, durable long term memory work queue."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from typing import Any

from ..config import USER_DATA_DIR
from ..logging_utils import get_logger
from .agent import MemoryAgent
from .file_memory import MemoryFileStore


IDLE_SECONDS = 60 * 60
MAINTENANCE_SECONDS = 24 * 60 * 60


class MemoryJobs:
    def __init__(self, backend) -> None:
        self.backend = backend
        self.logger = get_logger("selp_agent.memory.jobs")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._agent: MemoryAgent | None = None

    @property
    def agent(self) -> MemoryAgent:
        if self._agent is None:
            self._agent = MemoryAgent(self.backend)
        return self._agent

    def start(self) -> None:
        with self.backend.store.transaction() as conn:
            initialized = conn.execute("SELECT value FROM memory_job_state WHERE key = 'initialized'").fetchone()
            if not initialized:
                conn.execute(
                    """INSERT INTO memory_extraction_state(session_id, last_extracted_message_id)
                       SELECT s.id, COALESCE(MAX(m.id), 0) FROM sessions s
                       LEFT JOIN messages m ON m.session_id = s.id GROUP BY s.id"""
                )
                conn.execute("INSERT INTO memory_job_state(key, value) VALUES('initialized', '1')")
        self.backend.store.execute("UPDATE memory_jobs SET status = 'queued' WHERE status = 'running' AND kind != 'recall'")
        self.backend.store.execute("UPDATE memory_jobs SET status = 'error', error = '查询因程序重启中断' WHERE status = 'running' AND kind = 'recall'")
        self._thread = threading.Thread(target=self._loop, name="memory-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            return not self._thread.is_alive()
        return True

    def enqueue_extract(self, session_id: str, until_message_id: int, kind: str = "extract") -> str | None:
        if not self.backend.memory_enabled:
            return None
        session = self.backend.store.sessions.get_session(session_id)
        if not session:
            return None
        now = time.time()
        with self.backend.store.transaction() as conn:
            row = conn.execute(
                "SELECT last_extracted_message_id FROM memory_extraction_state WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if until_message_id <= (row[0] if row else 0):
                return None
            failed = conn.execute(
                """SELECT until_message_id, updated_at FROM memory_jobs
                   WHERE session_id = ? AND kind = 'extract' AND status = 'error'
                   ORDER BY updated_at DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
            if failed and until_message_id <= failed["until_message_id"] and now - failed["updated_at"] < 3600:
                return None
            queued = conn.execute(
                "SELECT id, until_message_id FROM memory_jobs WHERE session_id = ? AND kind = 'extract' AND status = 'queued' ORDER BY created_at LIMIT 1",
                (session_id,),
            ).fetchone()
            if queued:
                conn.execute("UPDATE memory_jobs SET until_message_id = MAX(until_message_id, ?), updated_at = ? WHERE id = ?",
                             (until_message_id, now, queued["id"]))
                return str(queued["id"])
            job_id = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO memory_jobs (id, kind, session_id, project_id, until_message_id, task, status, notify_user, created_at, updated_at)
                   VALUES (?, 'extract', ?, ?, ?, ?, 'queued', 0, ?, ?)""",
                (job_id, session_id, session["project_id"], until_message_id, kind, now, now),
            )
            return job_id

    def enqueue_remember(self, session_id: str, task: str, until_message_id: int) -> str:
        session = self.backend.store.sessions.get_session(session_id)
        if not session:
            raise ValueError("会话不存在")
        job_id = uuid.uuid4().hex
        now = time.time()
        self.backend.store.execute(
            """INSERT INTO memory_jobs (id, kind, session_id, project_id, until_message_id, task, status, notify_user, created_at, updated_at)
               VALUES (?, 'remember', ?, ?, ?, ?, 'queued', 1, ?, ?)""",
            (job_id, session_id, session["project_id"], until_message_id, task, now, now),
        )
        return job_id

    def notifications(self, session_id: str, after: float) -> dict[str, Any]:
        rows = self.backend.store.fetchall(
            """SELECT id, status, error, updated_at FROM memory_jobs
               WHERE session_id = ? AND notify_user = 1 AND status IN ('completed', 'error') AND updated_at > ?
               ORDER BY updated_at""",
            (session_id, after),
        )
        pending = self.backend.store.fetchone(
            """SELECT 1 FROM memory_jobs WHERE session_id = ? AND notify_user = 1
               AND status IN ('queued', 'running') LIMIT 1""",
            (session_id,),
        )
        return {"jobs": [dict(row) for row in rows], "pending": pending is not None}

    def recall(self, session_id: str, project_id: str, query: str) -> str:
        job_id = uuid.uuid4().hex
        now = time.time()
        self.backend.store.execute(
            """INSERT INTO memory_jobs
               (id, kind, session_id, project_id, task, status, created_at, updated_at)
               VALUES (?, 'recall', ?, ?, ?, 'running', ?, ?)""",
            (job_id, session_id, project_id, query, now, now),
        )
        try:
            answer = self.agent.run(
                "recall",
                "按主 Agent 提供的明确主题查找相关记忆，只返回有用结论、事件 ID 和可核对的来源。主题：" + query,
                project_id, job_id=job_id,
            )
        except Exception as exc:
            self.backend.store.execute(
                "UPDATE memory_jobs SET status = 'error', error = ?, updated_at = ? WHERE id = ?",
                (str(exc)[:1000], time.time(), job_id),
            )
            raise
        self.backend.store.execute(
            "UPDATE memory_jobs SET status = 'completed', updated_at = ? WHERE id = ?",
            (time.time(), job_id),
        )
        return answer

    def list_records(self, offset: int = 0, limit: int = 30) -> list[dict[str, Any]]:
        rows = self.backend.store.fetchall(
            """SELECT j.id, j.kind, j.session_id, s.title AS session_title, j.project_id,
                      CASE WHEN j.kind = 'maintenance' THEN '' ELSE j.task END AS task,
                      j.status, j.error, j.created_at, j.updated_at
               FROM memory_jobs j LEFT JOIN sessions s ON s.id = j.session_id
               ORDER BY j.created_at DESC LIMIT ? OFFSET ?""",
            (limit, offset),
        )
        return [dict(row) for row in rows]

    def get_record(self, job_id: str) -> dict[str, Any] | None:
        row = self.backend.store.fetchone(
            """SELECT j.id, j.kind, j.session_id, s.title AS session_title, j.project_id,
                      CASE WHEN j.kind = 'maintenance' THEN '' ELSE j.task END AS task,
                      j.status, j.error, j.created_at, j.updated_at
               FROM memory_jobs j LEFT JOIN sessions s ON s.id = j.session_id
               WHERE j.id = ?""",
            (job_id,),
        )
        return dict(row) if row else None

    def record_steps(self, job_id: str, after: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.backend.store.fetchall(
            """SELECT id, kind, content, tool_name, tool_args_json, tool_call_id, created_at
               FROM memory_job_steps WHERE job_id = ? AND id > ? ORDER BY id LIMIT ?""",
            (job_id, after, limit),
        )
        return [dict(row) for row in rows]

    def _schedule_idle(self) -> None:
        candidates = self.backend.store.fetchall(
            """SELECT s.id, MAX(m.id) AS last_id FROM sessions s
               JOIN messages m ON m.session_id = s.id
               LEFT JOIN memory_extraction_state state ON state.session_id = s.id
               WHERE s.updated_at <= ?
               GROUP BY s.id
               HAVING MAX(m.id) > MAX(COALESCE(state.last_extracted_message_id, 0))
               ORDER BY s.updated_at""",
            (time.time() - IDLE_SECONDS,),
        )
        selected = 0
        for row in candidates:
            if selected >= 5:
                break
            if self.backend.run_manager.is_running(row["id"]):
                continue
            if self.enqueue_extract(row["id"], row["last_id"], "idle"):
                selected += 1

    def _fingerprint(self) -> str:
        root = USER_DATA_DIR / "memory"
        digest = hashlib.sha256()
        paths = [root / "global.md", *(USER_DATA_DIR / "projects").glob("*/project.md")]
        for path in sorted((p for p in paths if p.is_file()), key=lambda p: str(p)):
            digest.update(str(path).encode("utf-8"))
            digest.update(path.read_bytes())
        for item in sorted(self.backend.events.index(), key=lambda value: value["id"]):
            event = self.backend.events.get(item["id"])
            if event:
                content = {key: event.get(key) for key in (
                    "id", "title", "summary", "keywords", "occurred_at", "source_project_id", "sources", "body",
                )}
                digest.update(json.dumps(content, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        return digest.hexdigest()

    def _schedule_maintenance(self) -> None:
        row = self.backend.store.fetchone("SELECT value FROM memory_job_state WHERE key = 'maintenance_at'")
        last = float(row["value"]) if row else 0
        if time.time() - last < MAINTENANCE_SECONDS:
            return
        attempt = self.backend.store.fetchone("SELECT value FROM memory_job_state WHERE key = 'maintenance_attempt_at'")
        if attempt and time.time() - float(attempt["value"]) < 3600:
            return
        pending = self.backend.store.fetchone("SELECT id FROM memory_jobs WHERE kind = 'maintenance' AND status IN ('queued', 'running') LIMIT 1")
        if pending:
            return
        failed = self.backend.store.fetchone(
            """SELECT id FROM memory_jobs WHERE kind = 'maintenance' AND status = 'error' AND created_at >= ?
               ORDER BY updated_at DESC LIMIT 1""",
            (last,),
        )
        now = time.time()
        with self.backend.store.transaction() as conn:
            if failed:
                conn.execute("UPDATE memory_jobs SET status = 'queued', error = NULL, updated_at = ? WHERE id = ?", (now, failed["id"]))
            else:
                conn.execute(
                    """INSERT INTO memory_jobs (id, kind, task, status, created_at, updated_at)
                       VALUES (?, 'maintenance', '', 'queued', ?, ?)""",
                    (uuid.uuid4().hex, now, now),
                )
            conn.execute("INSERT INTO memory_job_state(key, value) VALUES('maintenance_attempt_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(now),))

    def _prune_finished(self) -> None:
        cutoff = time.time() - 30 * 86400
        self.backend.store.execute(
            "DELETE FROM memory_jobs WHERE status IN ('completed', 'error') AND updated_at < ?",
            (cutoff,),
        )

    def _claim(self) -> dict[str, Any] | None:
        with self.backend.store.transaction() as conn:
            row = conn.execute(
                """SELECT * FROM memory_jobs WHERE status = 'queued'
                   ORDER BY CASE kind WHEN 'remember' THEN 0 WHEN 'extract' THEN 1 ELSE 2 END, created_at LIMIT 1"""
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE memory_jobs SET status = 'running', updated_at = ? WHERE id = ?", (time.time(), row["id"]))
            return dict(row)

    def _run_job(self, job: dict[str, Any]) -> bool:
        kind = job["kind"]
        if kind == "maintenance":
            fingerprint = self._fingerprint()
            last = self.backend.store.fetchone("SELECT value FROM memory_job_state WHERE key = 'maintenance_fingerprint'")
            state = json.loads(job["task"]) if job["task"] else None
            if state is not None or not last or last["value"] != fingerprint:
                if state is None:
                    projects = [item["id"] for item in self.backend.store.projects.list_all()]
                    event_ids = [item["id"] for item in self.backend.events.index()]
                    project_batches = [{"kind": "projects", "ids": projects[i:i + 8]} for i in range(0, len(projects), 8)]
                    event_batches = [{"kind": "events", "ids": event_ids[i:i + 30]} for i in range(0, len(event_ids), 30)]
                    batches = (project_batches or [{"kind": "projects", "ids": []}]) + event_batches
                    state = {"batches": batches, "position": 0}
                for position in range(state["position"], len(state["batches"])):
                    batch = state["batches"][position]
                    if batch["kind"] == "projects":
                        global_content = MemoryFileStore("default").read_full("global")
                        documents = [
                            {"project_id": pid, "content": MemoryFileStore(pid).read_full("project")}
                            for pid in batch["ids"] if self.backend.store.projects.get(pid)
                        ]
                        task = "" if not global_content.strip() and not any(item["content"].strip() for item in documents) else (
                            "每日检查：核对全局和以下全部项目记忆的重复、冲突及过时指示。项目规则可以是全局规则的明确例外。"
                            "只在确有问题时整合，不写流水账。\n"
                            + json.dumps({"global": global_content,
                                          "projects": documents}, ensure_ascii=False)
                        )
                    else:
                        index = {item["id"]: item for item in self.backend.events.index()}
                        catalog = [index[event_id] for event_id in batch["ids"] if event_id in index]
                        task = (
                            "每日检查：逐条审视以下事件索引摘要，搜索整个索引中可能属于同一事件或互相冲突的记忆。"
                            "有疑点时读取事件正文和来源，再整合；时间相近本身不是合并依据。"
                            "没有疑点则不修改。\n" + json.dumps(catalog, ensure_ascii=False)
                        )
                    if task.strip():
                        self.agent.run("maintenance", task, "default", job_id=job["id"])
                    state["position"] = position + 1
                    self.backend.store.execute("UPDATE memory_jobs SET task = ?, updated_at = ? WHERE id = ?",
                                               (json.dumps(state, ensure_ascii=False), time.time(), job["id"]))
                    urgent = self.backend.store.fetchone(
                        "SELECT id FROM memory_jobs WHERE status = 'queued' AND kind != 'maintenance' LIMIT 1"
                    )
                    if urgent:
                        return False
            now = time.time()
            self.backend.store.execute("INSERT INTO memory_job_state(key, value) VALUES('maintenance_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(now),))
            self.backend.store.execute("INSERT INTO memory_job_state(key, value) VALUES('maintenance_fingerprint', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (self._fingerprint(),))
            return True

        session_id = job["session_id"]
        session = self.backend.store.sessions.get_session(session_id)
        if not session:
            return True
        project_id = session["project_id"]
        end = int(job["until_message_id"])
        if kind == "extract":
            row = self.backend.store.fetchone("SELECT last_extracted_message_id FROM memory_extraction_state WHERE session_id = ?", (session_id,))
            previous = int(row["last_extracted_message_id"]) if row else 0
            while previous < end:
                chunk_end = self._next_extract_boundary(session_id, previous, end)
                if chunk_end <= previous:
                    break
                source = {"session_id": session_id, "start_message_id": previous + 1, "until_message_id": chunk_end}
                self.agent.run("extract", "提取本次新增会话中的长期有用信息；先搜索已有记忆，合并同一事件。没有值得记录的内容就不要写入。", project_id, source, job_id=job["id"])
                self.backend.store.execute(
                    """INSERT INTO memory_extraction_state(session_id, last_extracted_message_id) VALUES (?, ?)
                       ON CONFLICT(session_id) DO UPDATE SET last_extracted_message_id = MAX(last_extracted_message_id, excluded.last_extracted_message_id)""",
                    (session_id, chunk_end),
                )
                previous = chunk_end
                urgent = self.backend.store.fetchone(
                    "SELECT id FROM memory_jobs WHERE status = 'queued' AND kind = 'remember' LIMIT 1"
                )
                if urgent and previous < end:
                    return False
        else:
            source = {"session_id": session_id, "start_message_id": 1, "until_message_id": end}
            self.agent.run("remember", f"主 Agent 主动请求记住或整理：{job['task']}。核对会话上下文和现有记忆后处理。", project_id, source, job_id=job["id"])
        return True

    def _next_extract_boundary(self, session_id: str, after_id: int, until_id: int) -> int:
        rows = self.backend.store.fetchall(
            """SELECT id, kind, LENGTH(content) AS size FROM messages
               WHERE session_id = ? AND id > ? AND id <= ? ORDER BY id LIMIT 100""",
            (session_id, after_id, until_id),
        )
        if not rows:
            return until_id
        total = 0
        selected = 0
        for index, row in enumerate(rows):
            size = int(row["size"] or 0)
            if index and total + size > 25000:
                break
            total += size
            selected = index
        if selected < len(rows) - 1:
            for index in range(selected, 0, -1):
                if rows[index]["kind"] == "user":
                    return int(rows[index - 1]["id"])
        return int(rows[selected]["id"])

    def _loop(self) -> None:
        next_scan = 0.0
        while not self._stop.is_set():
            if not self.backend.memory_enabled:
                self._stop.wait(3)
                continue
            try:
                now = time.time()
                if now >= next_scan:
                    self._schedule_idle()
                    self._schedule_maintenance()
                    self._prune_finished()
                    next_scan = now + 60
                job = self._claim()
                if job:
                    try:
                        complete = self._run_job(job)
                        status, error = ("completed" if complete else "queued"), None
                    except Exception as exc:
                        self.logger.exception("记忆任务失败: %s", job["id"])
                        status, error = "error", str(exc)[:1000]
                    self.backend.store.execute("UPDATE memory_jobs SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                                               (status, error, time.time(), job["id"]))
                    continue
            except Exception:
                self.logger.exception("记忆任务调度失败")
            self._stop.wait(3)
