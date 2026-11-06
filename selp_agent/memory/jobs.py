"""Serialized, durable long term memory work queue."""

from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any

from ..logging_utils import get_logger
from .agent import MemoryAgent
from .conversation import ConversationHistory
from .file_memory import MemoryFileStore


# 闲时提取：会话闲置满 6 小时，说明这一段工作告一段落。
IDLE_SECONDS = 6 * 60 * 60
# 未提内容已经跨了 12 小时（一直用、从不停下来的会话就靠它兜底）。
STALE_SECONDS = 12 * 60 * 60
# 单轮扫描最多入队多少个会话，剩下的下一轮接着排。
ENQUEUE_BATCH = 20
# 一次只提 20 轮，剩下的接着排下一批。
ROUND_BATCH_TURNS = 20
# 只看最近 7 天有消息的会话，更早的旧会话不再补提。
SCHEDULE_WINDOW_SECONDS = 7 * 86400
# 全局整理每天查一次，每次只做一部分（超容量的记忆文件除外）。
MAINTENANCE_SECONDS = 24 * 60 * 60
# 一次整理几条事件链，不看超容量文件；一条链 30 个待体检时，这批是 60 条。
EVENT_CHAINS_PER_SCAN = 30
MAINTENANCE_SCAN_LIMIT = 2
# 记忆文件超过 70% 就安排整理，目标是压回 60%，留出后续写入的余量。
CAPACITY_TRIGGER_RATIO = 0.7
CAPACITY_TARGET_RATIO = 0.6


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

    def enqueue_extract(self, session_id: str, until_message_id: int, kind: str = "idle") -> str | None:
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
        with self.backend.store.transaction() as conn:
            conn.execute(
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

    def recall(self, session_id: str, project_id: str, task: str) -> str:
        job_id = uuid.uuid4().hex
        now = time.time()
        self.backend.store.execute(
            """INSERT INTO memory_jobs
               (id, kind, session_id, project_id, task, status, created_at, updated_at)
               VALUES (?, 'recall', ?, ?, ?, 'running', ?, ?)""",
            (job_id, session_id, project_id, task, now, now),
        )
        try:
            answer = self.agent.run(
                "recall",
                "主 Agent 交办的记忆查询任务：\n" + task,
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

    def _schedule_extract(self) -> None:
        """闲时提取：会话闲置满 6 小时，或未提内容已经跨了 12 小时，就排一批。

        两个判据都只看时间，不看轮数：
        - 闲置：最后一条消息距今 ≥ 6 小时，这段工作告一段落；
        - 跨度：游标之后的内容已经压了 ≥ 12 小时。一直用、从不停下来的会话
          靠它兜底，否则永远等不到闲置。

        每批 20 轮，游标追平了就不再入队；没有新内容也不会重复跑。
        """
        now = time.time()
        candidates = self.backend.store.fetchall(
            """SELECT s.id, MAX(m.id) AS last_id, MAX(m.created_at) AS last_at,
                      COALESCE(MAX(state.last_extracted_message_id), 0) AS cursor
               FROM sessions s
               JOIN messages m ON m.session_id = s.id
               LEFT JOIN memory_extraction_state state ON state.session_id = s.id
               WHERE m.created_at >= ?
               GROUP BY s.id
               HAVING MAX(m.id) > COALESCE(MAX(state.last_extracted_message_id), 0)
               ORDER BY last_at DESC""",
            (now - SCHEDULE_WINDOW_SECONDS,),
        )
        selected = 0
        for row in candidates:
            if selected >= ENQUEUE_BATCH:
                break
            session_id = row["id"]
            cursor, last_id, last_at = int(row["cursor"] or 0), int(row["last_id"]), float(row["last_at"] or 0)
            idle = now - last_at >= IDLE_SECONDS
            stale = not idle and now - self._cursor_time(session_id, cursor) >= STALE_SECONDS
            if not (idle or stale):
                continue
            # 已排队或在跑的不重复入队，等它跑完再排下一批。
            busy = self.backend.store.fetchone(
                """SELECT id FROM memory_jobs WHERE session_id = ? AND kind = 'extract'
                   AND status IN ('queued', 'running') LIMIT 1""",
                (session_id,),
            )
            if busy:
                continue
            if self.backend.run_manager.is_running(session_id):
                continue
            until = self._batch_end(session_id, cursor, last_id)
            # 末轮没跑完时边界退到它之前；退完没有可提内容就等下轮再排。
            if until <= cursor:
                continue
            if self.enqueue_extract(session_id, until, "idle" if idle else "catchup"):
                selected += 1

    def _cursor_time(self, session_id: str, cursor: int) -> float:
        """未提内容从什么时候开始：游标之后第一条消息的时间。没新消息就返回 0（不会触发）。"""
        row = self.backend.store.fetchone(
            "SELECT MIN(created_at) AS first_at FROM messages WHERE session_id = ? AND id > ?",
            (session_id, cursor),
        )
        return float(row["first_at"] or 0) if row else 0.0

    def _batch_end(self, session_id: str, cursor: int, last_id: int) -> int:
        """这一批的边界：最多 20 轮，切在第 21 轮用户消息之前，不留半轮。

        末轮没跑完（interrupted、cancelled 或没有最终答复）时，边界退到这一轮之前：
        这一轮没有结论可提，等它完成后由下一批带上。中间的轮次中断不影响，
        它们的用户输入已经影响了后续对话，照常进本批。
        退完不跨过游标时返回 cursor，调用方据此跳过这次入队。
        """
        rows = self.backend.store.fetchall(
            """SELECT id FROM messages WHERE session_id = ? AND id > ?
               AND role = 'user' AND kind = 'user' ORDER BY id LIMIT ?""",
            (session_id, cursor, ROUND_BATCH_TURNS + 1),
        )
        boundary = last_id
        if len(rows) > ROUND_BATCH_TURNS:
            boundary = max(int(rows[ROUND_BATCH_TURNS]["id"]) - 1, cursor + 1)
        turn = ConversationHistory(self.backend.store).turn_ending_at(session_id, boundary)
        if turn and turn["status"] != "completed":
            boundary = max(int(turn["turn_id"]) - 1, cursor)
        return boundary

    def _oversized_memory(self) -> list[tuple[str, str]]:
        """Only memories close to the cap need work; smaller ones are left alone."""
        targets: list[tuple[str, str]] = []
        document = MemoryFileStore("default")
        if len(document.read_full("global")) > self._trigger(document):
            targets.append(("global", "default"))
        for project in self.backend.store.projects.list_all():
            document = MemoryFileStore(project["id"])
            if len(document.read_full("project")) > self._trigger(document):
                targets.append(("project", project["id"]))
        return targets

    @staticmethod
    def _trigger(document: MemoryFileStore) -> int:
        return int(document.max_chars * CAPACITY_TRIGGER_RATIO)

    @staticmethod
    def _target(document: MemoryFileStore) -> int:
        return int(document.max_chars * CAPACITY_TARGET_RATIO)

    def _maintenance_memory_batches(self) -> list[dict[str, Any]]:
        """超容量的记忆文件：写不进去就是硬风险，有一次做一次，不受当日限量。"""
        return [
            {"kind": "memory", "scope": scope, "project_id": project_id}
            for scope, project_id in self._oversized_memory()
        ]

    def _event_queue(self) -> list[list[str]] | None:
        """待体检的链批次。

        有未跑完的队列就接着跑（这次已经跑过的不会再发）；没有就重建。
        链没有变化（指纹相同）返回 None，表示这一轮不用体检。
        整理只看每条链的起点：扫的量是链的条数，不是事件总数。
        """
        row = self.backend.store.fetchone(
            "SELECT value FROM memory_job_state WHERE key = 'event_review_queue'"
        )
        if row:
            try:
                queue = json.loads(row["value"])
                if isinstance(queue, list) and queue:
                    return queue
            except (TypeError, ValueError):
                pass
        saved = self.backend.store.fetchone(
            "SELECT value FROM memory_job_state WHERE key = 'event_review_fingerprint'"
        )
        if saved and saved["value"] == self.backend.events.fingerprint():
            return None
        roots = [item["id"] for item in self.backend.events.roots()]
        return [roots[i:i + EVENT_CHAINS_PER_SCAN] for i in range(0, len(roots), EVENT_CHAINS_PER_SCAN)]

    def _save_event_queue(self, queue: list[list[str]]) -> None:
        if queue:
            self.backend.store.execute(
                "INSERT INTO memory_job_state(key, value) VALUES('event_review_queue', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (json.dumps(queue, ensure_ascii=False),),
            )
        else:
            self.backend.store.execute("DELETE FROM memory_job_state WHERE key = 'event_review_queue'")

    def _memory_task(self, batch: dict[str, Any]) -> str:
        scope, project_id = batch["scope"], batch["project_id"]
        document = MemoryFileStore(project_id)
        content = document.read_full(scope)
        target = self._target(document)
        if len(content) <= self._trigger(document):
            return ""
        project = self.backend.store.projects.get(project_id)
        label = "全局记忆" if scope == "global" else f"项目记忆（{project['name'] if project else project_id}）"
        reference = "" if scope == "global" else MemoryFileStore("default").read_full("global")
        return (
            f"容量整理：{label} 当前 {len(content)} 字符，上限 {document.max_chars} 字符，需要压到 {target} 字符以内。\n"
            "目标文件的内容、字符数和 revision 在下方 JSON 中，可直接用于 save_memory。\n"
            "只修改目标文件，参考材料不得修改。\n"
            "保留标准：下次动手必须遵守的约束、入口和判断依据；一次性数字（体积、耗时、版本号、端口）、"
            "已完成任务的实现细节、排查过程和命令输出属于低价值密度内容。\n"
            "处理顺序：删除已经不需要的条目，合并重复条目，最后压缩表述。\n"
            "不要通过缩写技术流程凑字数；结束时目标文件必须不超过目标字符数。\n"
            + json.dumps({"target": {"scope": scope, "project_id": project_id, "chars": len(content),
                                      "target_chars": target, "revision": document.revision(scope)},
                          "content": content, "reference_global": reference}, ensure_ascii=False)
        )

    def _maintenance_task(self, batch: dict[str, Any]) -> str:
        if batch["kind"] == "memory":
            return self._memory_task(batch)
        # 链体检：只给每条链的起点标题，让模型去判断哪些链其实是同一件事。
        roots = {item["id"]: item for item in self.backend.events.roots()}
        catalog = [roots[event_id] for event_id in batch["ids"] if event_id in roots]
        return (
            "链体检：下面是若干条事件链的起点。看看其中哪些链其实是同一件事的不同阶段，"
            "或者链内有没有接错、重复的事件。有疑点时用 read_event_thread 拉整条链核对，"
            "确认后用 reconnect_event 合并或改接；没疑点则不修改。时间相近本身不是合并依据。\n"
            + json.dumps(catalog, ensure_ascii=False)
        )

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

    def _run_maintenance(self, job: dict[str, Any]) -> bool:
        """一轮整理：超容量文件全做，事件链只做几批，剩下的下次接着做。

        超容量不封顶：写不进新内容属于硬风险，有必要就做；链体检只是维护质量，可以慢慢轮。
        链队列存在 memory_job_state，跑完一批就删一批，中途断掉下次接着跑。
        """
        memory_batches = self._maintenance_memory_batches()
        queue = self._event_queue()
        rounds = 0
        for index, batch in enumerate(memory_batches, start=1):
            task = self._memory_task(batch)
            if task.strip():
                self.agent.run("maintenance", task, "default", job_id=job["id"])
            self._note_progress(job, f"记忆文件 {index}/{len(memory_batches)}")
        if queue:
            while queue and rounds < MAINTENANCE_SCAN_LIMIT:
                batch = {"kind": "events", "ids": queue[0]}
                task = self._maintenance_task(batch)
                if task.strip():
                    self.agent.run("maintenance", task, "default", job_id=job["id"])
                queue = queue[1:]
                rounds += 1
                self._save_event_queue(queue)
                self._note_progress(job, f"事件链 {len(batch['ids'])} 条")
                urgent = self.backend.store.fetchone(
                    "SELECT id FROM memory_jobs WHERE status = 'queued' AND kind != 'maintenance' LIMIT 1"
                )
                if urgent:
                    # 队列已落盘，剩下的下次接着跑。
                    return False
        if queue:
            # 这一轮只做了一部分，还没转完一圈，明天继续。
            self._mark_maintenance_run()
            return True
        # 队列空了：这一圈算做完，把「已完成」记成当前指纹，链没变化就不再重复体检。
        self.backend.store.execute(
            "INSERT INTO memory_job_state(key, value) VALUES('event_review_fingerprint', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (self.backend.events.fingerprint(),),
        )
        self._mark_maintenance_run()
        return True

    def _mark_maintenance_run(self) -> None:
        self.backend.store.execute(
            "INSERT INTO memory_job_state(key, value) VALUES('maintenance_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(time.time()),),
        )

    def _note_progress(self, job: dict[str, Any], note: str) -> None:
        """记一下这轮做完了什么，方便在任务详情里看进度。"""
        try:
            state = json.loads(job["task"]) if job["task"] else {}
        except (TypeError, ValueError):
            state = {}
        state["done"] = int(state.get("done") or 0) + 1
        state["last"] = note
        self.backend.store.execute(
            "UPDATE memory_jobs SET task = ?, updated_at = ? WHERE id = ?",
            (json.dumps(state, ensure_ascii=False), time.time(), job["id"]),
        )

    def _run_job(self, job: dict[str, Any]) -> bool:
        kind = job["kind"]
        if kind == "maintenance":
            return self._run_maintenance(job)

        session_id = job["session_id"]
        session = self.backend.store.sessions.get_session(session_id)
        if not session:
            return True
        project_id = session["project_id"]
        end = int(job["until_message_id"])
        # 摘要从 session_summaries 版本历史取「边界 <= 任务边界」的那一版：
        # 任务创建到执行之间又发生压缩时，新版本边界更大、超出本次范围，会被自动排除。
        summary_snapshot = self.backend.store.summaries.get_summary_for_boundary(session_id, end)
        if kind == "extract":
            row = self.backend.store.fetchone("SELECT last_extracted_message_id FROM memory_extraction_state WHERE session_id = ?", (session_id,))
            previous = int(row["last_extracted_message_id"]) if row else 0
            if previous < end:
                source = {"session_id": session_id, "start_message_id": previous + 1, "until_message_id": end}
                self.agent.run(
                    "extract",
                    "把这段对话里有实质内容的事记成事件：这一步发生了什么、结论变成了什么。"
                    "任务里已经给了本会话最近的事件，据此判断本次是它们的延续还是新开一件事；"
                    "没有实质内容就回复“无需记录”，不要为了交差而写。",
                    project_id, source, job_id=job["id"], summary_snapshot=summary_snapshot,
                )
                self.backend.store.execute(
                    """INSERT INTO memory_extraction_state(session_id, last_extracted_message_id) VALUES (?, ?)
                       ON CONFLICT(session_id) DO UPDATE SET last_extracted_message_id = MAX(last_extracted_message_id, excluded.last_extracted_message_id)""",
                    (session_id, end),
                )
        else:
            source = {"session_id": session_id, "start_message_id": 1, "until_message_id": end}
            self.agent.run("remember", f"主 Agent 主动请求记住或整理：{job['task']}。核对会话上下文和现有记忆后处理。", project_id, source, job_id=job["id"], summary_snapshot=summary_snapshot)
        return True

    def _loop(self) -> None:
        next_scan = 0.0
        while not self._stop.is_set():
            if not self.backend.memory_enabled:
                self._stop.wait(3)
                continue
            try:
                now = time.time()
                if now >= next_scan:
                    self._schedule_extract()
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
