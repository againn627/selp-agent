"""Serialized, durable long term memory work queue."""

from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import CancelledError
from typing import Any

from ..logging_utils import get_logger
from .agent import MemoryAgent
from .conversation import ConversationHistory
from .file_memory import MemoryFileStore


# 闲时提取：会话闲置满 12 小时，说明这一段工作告一段落。
IDLE_SECONDS = 12 * 60 * 60
# 未提内容已经跨了 24 小时（一直用、从不停下来的会话就靠它兜底）。
STALE_SECONDS = 24 * 60 * 60
# 单轮扫描最多入队多少个会话，剩下的下一轮接着排。
ENQUEUE_BATCH = 20
# 一次只提 40 轮，剩下的接着排下一批。
ROUND_BATCH_TURNS = 40
# 只看最近 7 天有消息的会话，更早的旧会话不再补提。
SCHEDULE_WINDOW_SECONDS = 7 * 86400
# 全局整理每天查一次，每次只做一部分（超容量的记忆文件除外）。
MAINTENANCE_SECONDS = 24 * 60 * 60
# 一次整理最多体检几条事件链；剩下的进队列，下次接着做。
EVENT_CHAINS_PER_SCAN = 10
# 记忆文件超过 70% 就安排整理，目标是压回 50%，一次整理留出足够余量。
CAPACITY_TRIGGER_RATIO = 0.7
CAPACITY_TARGET_RATIO = 0.5

# 提取拆成两类 job，各自一个游标，互不阻塞。
EXTRACT_KINDS = ("extract_memory", "extract_event")
# 游标列：memory_jobs.kind 到这里对应的字段名。
CURSOR_COLUMNS = {
    "extract_memory": "last_extracted_message_id",
    "extract_event": "event_extracted_message_id",
}

# 两个提取任务的指引。只交代本任务要什么，不重复提示词里已经写好的规则。
EXTRACT_TASKS = {
    "extract_memory": "看看这段对话里有没有值得长期保留的全局记忆或项目记忆；"
                      "没有就回复“无需提取”。",
    "extract_event": "看看这段对话里有没有值得记录的经历；有就写成事件，"
                     "没有就回复“无需记录”。",
}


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
                # 标志位和实际行可能对不上（库被动过、旧版本写过游标），这里必须幂等：
                # 已有游标的会话保留原值，只给缺的会话补一行，否则一冲突就整个后端起不来。
                conn.execute(
                    """INSERT OR IGNORE INTO memory_extraction_state
                       (session_id, last_extracted_message_id, event_extracted_message_id)
                       SELECT s.id, COALESCE(MAX(m.id), 0), COALESCE(MAX(m.id), 0) FROM sessions s
                       LEFT JOIN messages m ON m.session_id = s.id GROUP BY s.id"""
                )
                conn.execute(
                    "INSERT INTO memory_job_state(key, value) VALUES('initialized', '1') "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
                )
        self.backend.store.execute(
            "UPDATE memory_jobs SET status = 'queued' WHERE status = 'running' AND kind != 'recall'")
        self.backend.store.execute(
            "UPDATE memory_jobs SET status = 'error', error = '查询因程序重启中断' WHERE status = 'running' AND kind = 'recall'")
        self._thread = threading.Thread(target=self._loop, name="memory-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            return not self._thread.is_alive()
        return True

    def _cursor(self, conn, session_id: str, kind: str) -> int:
        """该任务在当前会话上的游标位置；没有行时返回 0。"""
        column = CURSOR_COLUMNS[kind]
        row = conn.execute(
            f"SELECT {column} AS cursor FROM memory_extraction_state WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return int(row["cursor"] or 0) if row else 0

    def _advance_cursor(self, session_id: str, kind: str, value: int) -> None:
        """推游标。只增不减，两类任务各推各的列。"""
        column = CURSOR_COLUMNS[kind]
        self.backend.store.execute(
            f"""INSERT INTO memory_extraction_state(session_id, {column}) VALUES (?, ?)
                ON CONFLICT(session_id) DO UPDATE SET {column} = MAX({column}, excluded.{column})""",
            (session_id, value),
        )

    def enqueue_extract(self, session_id: str, until_message_id: int, kind: str,
                        trigger: str = "idle") -> str | None:
        """入队一条提取任务。kind 是 extract_memory 或 extract_event，trigger 是触发原因。"""
        if not self.backend.memory_enabled or kind not in CURSOR_COLUMNS:
            return None
        now = time.time()
        with self.backend.store.transaction() as conn:
            session = self.backend.store.sessions.get_session(session_id)
            if not session:
                return None
            if until_message_id <= self._cursor(conn, session_id, kind):
                return None
            failed = conn.execute(
                """SELECT until_message_id, updated_at FROM memory_jobs
                   WHERE session_id = ? AND kind = ? AND status = 'error'
                   ORDER BY updated_at DESC LIMIT 1""",
                (session_id, kind),
            ).fetchone()
            if failed and until_message_id <= failed["until_message_id"] and now - failed["updated_at"] < 3600:
                return None
            queued = conn.execute(
                "SELECT id, until_message_id FROM memory_jobs WHERE session_id = ? AND kind = ? AND status = 'queued' ORDER BY created_at LIMIT 1",
                (session_id, kind),
            ).fetchone()
            if queued:
                conn.execute("UPDATE memory_jobs SET until_message_id = MAX(until_message_id, ?), updated_at = ? WHERE id = ?",
                             (until_message_id, now, queued["id"]))
                return str(queued["id"])
            job_id = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO memory_jobs (id, kind, session_id, project_id, until_message_id, task, status, notify_user, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?)""",
                (job_id, kind, session_id, session["project_id"], until_message_id, trigger, now, now),
            )
            return job_id

    def enqueue_remember(self, session_id: str, task: str, until_message_id: int) -> str:
        job_id = uuid.uuid4().hex
        now = time.time()
        with self.backend.store.transaction() as conn:
            session = self.backend.store.sessions.get_session(session_id)
            if not session:
                raise ValueError("会话不存在")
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

    def recall(self, session_id: str, project_id: str, task: str, *, context: dict | None = None) -> str:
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
                project_id, job_id=job_id, caller_session_id=session_id, caller_context=context,
            )
            if ((context or {}).get("cancelled") or {}).get("value"):
                raise CancelledError("记忆查询已取消")
        except CancelledError:
            self.backend.store.execute(
                "UPDATE memory_jobs SET status = 'cancelled', error = NULL, updated_at = ? WHERE id = ?",
                (time.time(), job_id),
            )
            raise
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
                      CASE WHEN j.kind LIKE 'maintenance%' THEN '' ELSE j.task END AS task,
                      j.status, j.error, j.created_at, j.updated_at
               FROM memory_jobs j LEFT JOIN sessions s ON s.id = j.session_id
               ORDER BY j.created_at DESC LIMIT ? OFFSET ?""",
            (limit, offset),
        )
        return [dict(row) for row in rows]

    def get_record(self, job_id: str) -> dict[str, Any] | None:
        row = self.backend.store.fetchone(
            """SELECT j.id, j.kind, j.session_id, s.title AS session_title, j.project_id,
                      CASE WHEN j.kind LIKE 'maintenance%' THEN '' ELSE j.task END AS task,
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

        记忆和事件各自一个游标，分别判断要不要入队：一边游标追平了不影响另一边。
        会话表只扫一遍，每批 20 轮；没有新内容也不会重复跑。
        """
        now = time.time()
        candidates = self.backend.store.fetchall(
            """SELECT s.id, MAX(m.id) AS last_id, MAX(m.created_at) AS last_at
               FROM sessions s
               JOIN messages m ON m.session_id = s.id
               WHERE m.created_at >= ?
               GROUP BY s.id
               ORDER BY last_at DESC""",
            (now - SCHEDULE_WINDOW_SECONDS,),
        )
        selected = 0
        for row in candidates:
            if selected >= ENQUEUE_BATCH:
                break
            session_id = row["id"]
            last_id, last_at = int(row["last_id"]), float(row["last_at"] or 0)
            idle = now - last_at >= IDLE_SECONDS
            if self.backend.run_manager.is_running(session_id):
                continue
            # 两个任务各看自己的游标：一个会话可能只差一边没提。
            progressed = False
            for kind in EXTRACT_KINDS:
                cursor = self._cursor_value(session_id, kind)
                if last_id <= cursor:
                    continue
                stale = not idle and now - self._cursor_time(session_id, cursor) >= STALE_SECONDS
                if not (idle or stale):
                    continue
                # 已排队或在跑的不重复入队，等它跑完再排下一批。
                busy = self.backend.store.fetchone(
                    """SELECT id FROM memory_jobs WHERE session_id = ? AND kind = ?
                       AND status IN ('queued', 'running') LIMIT 1""",
                    (session_id, kind),
                )
                if busy:
                    continue
                until = self._batch_end(session_id, cursor, last_id)
                # 末轮没跑完时边界退到它之前；退完没有可提内容就等下轮再排。
                if until <= cursor:
                    continue
                if self.enqueue_extract(session_id, until, kind, "idle" if idle else "catchup"):
                    progressed = True
            if progressed:
                selected += 1

    def _cursor_value(self, session_id: str, kind: str) -> int:
        row = self.backend.store.fetchone(
            f"SELECT {CURSOR_COLUMNS[kind]} AS cursor FROM memory_extraction_state WHERE session_id = ?",
            (session_id,),
        )
        return int(row["cursor"] or 0) if row else 0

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
            boundary = max(int(turn["anchor_message_id"]) - 1, cursor)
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

    def _event_watermark(self) -> float:
        row = self.backend.store.fetchone(
            "SELECT value FROM memory_job_state WHERE key = 'event_review_watermark'"
        )
        if row:
            return float(row["value"])
        # 水位从没设过（全新库或首次升级）：历史事件视为已体检，水位直接推到当前最大值。
        # 这是一条通用初始化规则，不针对任何旧版本；之后只由整理成功推进。
        initial = float(self.backend.store.fetchone(
            "SELECT COALESCE(MAX(created_at), 0) AS m FROM event_steps"
        )["m"])
        self.backend.store.execute(
            "INSERT OR IGNORE INTO memory_job_state(key, value) VALUES('event_review_watermark', ?)",
            (str(initial),),
        )
        return initial

    def _has_event_work(self) -> bool:
        """只读检查：有未完成队列，或水位之后还有新事件。不写库。"""
        row = self.backend.store.fetchone(
            "SELECT value FROM memory_job_state WHERE key = 'event_review_batch'"
        )
        if row:
            try:
                batch = json.loads(row["value"])
                if isinstance(batch, dict) and batch.get("ids"):
                    return True
            except (TypeError, ValueError):
                pass
        roots, _ = self.backend.events.root_ids_since(self._event_watermark())
        return bool(roots)

    def _load_event_batch(self) -> dict[str, Any]:
        """待体检批次：{"ids": [链起点...], "watermark": 本批次覆盖的 created_at 上界}。

        没有未完成批次时，用水位一次扫出区间内全部新链（不截断，避免同链跨批重复），
        存成队列；每次只取前 EVENT_CHAINS_PER_SCAN 条做，剩下的下次接着做。
        没有新事件就返回空批次。改接、删除是整理自己的写操作，不触发重扫。
        """
        row = self.backend.store.fetchone(
            "SELECT value FROM memory_job_state WHERE key = 'event_review_batch'"
        )
        if row:
            try:
                batch = json.loads(row["value"])
                if (isinstance(batch, dict) and isinstance(batch.get("ids"), list)
                        and all(isinstance(x, str) for x in batch["ids"])):
                    return batch
            except (TypeError, ValueError):
                pass
        roots, latest = self.backend.events.root_ids_since(self._event_watermark())
        batch = {"ids": roots, "watermark": latest}
        if roots:
            self._save_event_batch(batch)
        return batch

    def _save_event_batch(self, batch: dict[str, Any]) -> None:
        """存当前待体检批次，中断后靠它恢复要体检哪些链。整批成功后删除。"""
        self.backend.store.execute(
            "INSERT INTO memory_job_state(key, value) VALUES('event_review_batch', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(batch, ensure_ascii=False),),
        )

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
            f"目标：{label}，当前 {len(content)} 字，上限 {document.max_chars} 字，需要压到 {target} 字以内。\n"
            "下面 JSON 是排队时的目标文件快照；写入前用 read_memory 获取最新内容和 revision：\n"
            + json.dumps({"target": {"scope": scope, "project_id": project_id, "chars": len(content),
                                      "target_chars": target, "revision": document.revision(scope)},
                          "content": content, "reference_global": reference}, ensure_ascii=False)
        )

    def _maintenance_task(self, batch: dict[str, Any]) -> str:
        if batch["kind"] == "memory":
            return self._memory_task(batch)
        # 一批链一次体检：起点标题给足，让模型判断链内有没有接错、重复、断线。
        roots = {item["id"]: item for item in self.backend.events.roots()}
        catalog = [roots[event_id] for event_id in batch["ids"] if event_id in roots]
        if not catalog:
            return ""
        return (
            "链体检：下面是若干条事件链的起点。逐条检查每条链内有没有接错、重复或断线的事件，"
            "以及它和其他链是否是同一件事的不同阶段。起点标题明显不同的，直接判定为独立，"
            "不用读正文和来源会话；只有主题高度相似、怀疑是同一件事时，"
            "才用 read_event_thread 看链目录、read_event 核对正文，必要时再定向读来源会话。"
            "确认后用 reconnect_event 合并或改接，没疑点就不修改。时间相近、项目相同都不是合并依据。\n"
            + json.dumps(catalog, ensure_ascii=False)
        )

    def _schedule_maintenance(self) -> None:
        """两类整理各排各的，各自 24 小时一次、失败 1 小时重试，互不阻塞。"""
        self._schedule_one_maintenance("maintenance_memory")
        self._schedule_one_maintenance("maintenance_events")

    def _schedule_one_maintenance(self, kind: str) -> None:
        at_key, attempt_key = f"{kind}_at", f"{kind}_attempt_at"
        row = self.backend.store.fetchone("SELECT value FROM memory_job_state WHERE key = ?", (at_key,))
        last = float(row["value"]) if row else 0
        now = time.time()
        if now - last < MAINTENANCE_SECONDS:
            return
        attempt = self.backend.store.fetchone("SELECT value FROM memory_job_state WHERE key = ?", (attempt_key,))
        if attempt and now - float(attempt["value"]) < 3600:
            return
        pending = self.backend.store.fetchone(
            "SELECT id FROM memory_jobs WHERE kind = ? AND status IN ('queued', 'running') LIMIT 1", (kind,))
        if pending:
            return
        # 没有待整理内容时只记录本次检查时间，不产生空任务；执行时仍重新检查。
        if kind == "maintenance_memory":
            has_work = bool(self._maintenance_memory_batches())
        else:
            has_work = self._has_event_work()
        if not has_work:
            self._mark_maintenance_run(kind)
            return
        failed = self.backend.store.fetchone(
            """SELECT id FROM memory_jobs WHERE kind = ? AND status = 'error' AND created_at >= ?
               ORDER BY updated_at DESC LIMIT 1""",
            (kind, last),
        )
        with self.backend.store.transaction() as conn:
            if failed:
                conn.execute("UPDATE memory_jobs SET status = 'queued', error = NULL, updated_at = ? WHERE id = ?",
                             (now, failed["id"]))
            else:
                conn.execute(
                    """INSERT INTO memory_jobs (id, kind, task, status, created_at, updated_at)
                       VALUES (?, ?, '', 'queued', ?, ?)""",
                    (uuid.uuid4().hex, kind, now, now),
                )
            conn.execute("INSERT INTO memory_job_state(key, value) VALUES(?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (attempt_key, str(now)))

    def _prune_finished(self) -> None:
        cutoff = time.time() - 30 * 86400
        self.backend.store.execute(
            "DELETE FROM memory_jobs WHERE status IN ('completed', 'error', 'cancelled') AND updated_at < ?",
            (cutoff,),
        )

    def _claim(self) -> dict[str, Any] | None:
        with self.backend.store.transaction() as conn:
            row = conn.execute(
                """SELECT * FROM memory_jobs WHERE status = 'queued'
                   ORDER BY CASE kind
                       WHEN 'remember' THEN 0
                       WHEN 'extract_memory' THEN 1
                       WHEN 'extract_event' THEN 2
                       ELSE 3 END, created_at LIMIT 1"""
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE memory_jobs SET status = 'running', updated_at = ? WHERE id = ?", (time.time(), row["id"]))
            return dict(row)

    def _run_maintenance_memory(self, job: dict[str, Any]) -> bool:
        """容量整理：超容量的文件全做，不封顶。写不进新内容属于硬风险。"""
        batches = self._maintenance_memory_batches()
        for index, batch in enumerate(batches, start=1):
            task = self._memory_task(batch)
            if task.strip():
                self.agent.run("maintenance_memory", task, batch["project_id"], job_id=job["id"])
            self._note_progress(job, f"记忆文件 {index}/{len(batches)}")
        self._mark_maintenance_run("maintenance_memory")
        return True

    def _run_maintenance_events(self, job: dict[str, Any]) -> bool:
        """链体检：每次最多做 EVENT_CHAINS_PER_SCAN 条链，剩下留在队列里。

        一条链跑完就从队列里移除并落盘，中断重跑不会重复已完成的链；
        队列空且水位已推到位时才结束。
        """
        batch = self._load_event_batch()
        ids = batch["ids"]
        if not ids:
            self._mark_maintenance_run("maintenance_events")
            return True
        todo = ids[:EVENT_CHAINS_PER_SCAN]
        rest = ids[EVENT_CHAINS_PER_SCAN:]
        task = self._maintenance_task({"kind": "events", "ids": todo})
        if task.strip():
            # 同一个 job 已有 steps 说明是中断后续跑：让 agent 从历史重建上下文接着做。
            has_history = self.backend.store.fetchone(
                "SELECT 1 FROM memory_job_steps WHERE job_id = ? LIMIT 1", (job["id"],))
            self.agent.run("maintenance_events", task, "default", job_id=job["id"],
                           resume_from_steps=bool(has_history))
        self._note_progress(job, f"事件链 {len(todo)} 条")
        if rest:
            # 这一批做完还有剩：只推进队列，水位不动，下次接着做剩下的链。
            self._save_event_batch({"ids": rest, "watermark": batch["watermark"]})
            return False
        # 队列清空：水位推进到本次区间上界，并清掉批次状态。
        with self.backend.store.transaction() as conn:
            conn.execute(
                "INSERT INTO memory_job_state(key, value) VALUES('event_review_watermark', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(batch["watermark"]),),
            )
            conn.execute("DELETE FROM memory_job_state WHERE key = 'event_review_batch'")
        self._mark_maintenance_run("maintenance_events")
        return True

    def _mark_maintenance_run(self, kind: str) -> None:
        self.backend.store.execute(
            "INSERT INTO memory_job_state(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"{kind}_at", str(time.time())),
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
        if kind == "maintenance_memory":
            return self._run_maintenance_memory(job)
        if kind == "maintenance_events":
            return self._run_maintenance_events(job)

        session_id = job["session_id"]
        with self.backend.store.transaction() as conn:
            session = self.backend.store.sessions.get_session(session_id)
            if not session:
                return True
            project_id = session["project_id"]
            conn.execute("UPDATE memory_jobs SET project_id = ? WHERE id = ?", (project_id, job["id"]))
        end = int(job["until_message_id"])
        # 摘要从 session_summaries 版本历史取「边界 <= 任务边界」的那一版：
        # 任务创建到执行之间又发生压缩时，新版本边界更大、超出本次范围，会被自动排除。
        summary_snapshot = self.backend.store.summaries.get_summary_for_boundary(session_id, end)
        if kind in CURSOR_COLUMNS:
            previous = self._cursor_value(session_id, kind)
            if previous >= end:
                return True
            source = {"session_id": session_id, "start_message_id": previous + 1, "until_message_id": end}
            self.agent.run(kind, EXTRACT_TASKS[kind], project_id, source,
                           job_id=job["id"], summary_snapshot=summary_snapshot)
            # 两类的游标各推各的：一边失败不影响另一边重跑。
            self._advance_cursor(session_id, kind, end)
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
