"""SQLite 记忆存储入口。"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..config import DATABASE_PATH, USER_DATA_DIR
from ..logging_utils import get_logger
from .change_store import ChangeStore
from .plan_store import PlanStore
from .project_store import ProjectStore
from .session_store import SessionStore
from .summary_store import SummaryStore


class MemoryStore:
    """统一管理记忆系统的 SQLite 连接、表结构和子存储对象。"""

    def __init__(self, db_path: str | None = None, tool_results_root: str | Path | None = None):
        self.logger = get_logger("selp_agent.memory.store")
        if db_path is None:
            db_path = str(DATABASE_PATH)
        path = Path(db_path)
        self.data_dir = path.resolve().parent.parent
        # 工具结果文件目录：默认与 MemoryManager 一致，测试可注入临时目录。
        self.tool_results_dir = Path(tool_results_root) if tool_results_root else USER_DATA_DIR / "tool_results"
        path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._init_tables()

        self.projects = ProjectStore(self)
        self.sessions = SessionStore(self)
        self.changes = ChangeStore(self)
        self.summaries = SummaryStore(self)
        self.plans = PlanStore(self)
        self.projects.ensure_default()

        self.logger.info("记忆数据库已初始化: %s", path)

    def _init_tables(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    root_path TEXT NOT NULL,
                    auxiliary_paths_json TEXT NOT NULL DEFAULT '[]',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    current_plan_id TEXT,
                    archived_at REAL,
                    context_tokens INTEGER,
                    context_tokens_estimated INTEGER NOT NULL DEFAULT 1,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_project_id ON sessions(project_id);

                CREATE TABLE IF NOT EXISTS session_usage (
                    session_id TEXT PRIMARY KEY,
                    prompt_tokens INTEGER NOT NULL,
                    cached_tokens INTEGER,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT,
                    code TEXT NOT NULL DEFAULT 'OK',
                    attachments TEXT NOT NULL DEFAULT '[]',
                    event_ids TEXT NOT NULL DEFAULT '[]',
                    tool_name TEXT,
                    tool_args_json TEXT,
                    tool_call_id TEXT,
                    sub_session_id TEXT,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id);
                /* 全局搜索按 kind 过滤：工具结果占字符量 94%，“只搜人话”靠它避开全表。 */
                CREATE INDEX IF NOT EXISTS idx_messages_kind ON messages(kind);

                CREATE TABLE IF NOT EXISTS sub_sessions (
                    id TEXT PRIMARY KEY,
                    parent_session_id TEXT NOT NULL,
                    agent_type TEXT NOT NULL,
                    title TEXT,
                    status TEXT,
                    input_file TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    FOREIGN KEY (parent_session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_sub_sessions_parent_id
                    ON sub_sessions(parent_session_id);

                CREATE TABLE IF NOT EXISTS sub_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sub_session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT,
                    code TEXT NOT NULL DEFAULT 'OK',
                    attachments TEXT NOT NULL DEFAULT '[]',
                    tool_name TEXT,
                    tool_args_json TEXT,
                    tool_call_id TEXT,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (sub_session_id) REFERENCES sub_sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_sub_messages_session_id
                    ON sub_messages(sub_session_id);

                CREATE TABLE IF NOT EXISTS session_summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    summary_text TEXT NOT NULL,
                    source_until_message_id INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_session_summaries_session_id
                    ON session_summaries(session_id);

                CREATE TABLE IF NOT EXISTS plans (
                    plan_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    plan_name TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    steps TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_plans_session_id ON plans(session_id);

                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    model_id TEXT,
                    status TEXT NOT NULL,
                    error TEXT,
                    started_at REAL NOT NULL,
                    finished_at REAL,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_runs_project_id ON runs(project_id);
                CREATE INDEX IF NOT EXISTS idx_runs_session_id ON runs(session_id);

                CREATE TABLE IF NOT EXISTS run_changes (
                    run_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    user_message_id INTEGER NOT NULL,
                    summary_json TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    partial INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_run_changes_session_id ON run_changes(session_id);

                CREATE TABLE IF NOT EXISTS memory_jobs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    session_id TEXT,
                    project_id TEXT,
                    until_message_id INTEGER NOT NULL DEFAULT 0,
                    task TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    notify_user INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memory_jobs_status ON memory_jobs(status, created_at);

                CREATE TABLE IF NOT EXISTS memory_job_steps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL REFERENCES memory_jobs(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    tool_name TEXT NOT NULL DEFAULT '',
                    tool_args_json TEXT NOT NULL DEFAULT '',
                    tool_call_id TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memory_job_steps_job_id ON memory_job_steps(job_id, id);

                CREATE TABLE IF NOT EXISTS memory_extraction_state (
                    session_id TEXT PRIMARY KEY,
                    last_extracted_message_id INTEGER NOT NULL DEFAULT 0,
                    event_extracted_message_id INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS memory_job_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS event_steps (
                    id TEXT PRIMARY KEY,
                    prev_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    keywords_json TEXT NOT NULL,
                    project_id TEXT NOT NULL DEFAULT '',
                    session_id TEXT NOT NULL DEFAULT '',
                    start_message_id INTEGER NOT NULL DEFAULT 0,
                    end_message_id INTEGER NOT NULL DEFAULT 0,
                    start_at REAL NOT NULL DEFAULT 0,
                    end_at REAL NOT NULL DEFAULT 0,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    last_used_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_event_prev ON event_steps(prev_id);
                CREATE INDEX IF NOT EXISTS idx_event_session
                    ON event_steps(session_id, start_message_id);
                CREATE INDEX IF NOT EXISTS idx_event_time ON event_steps(start_at DESC);

                """
            )
            # 旧库补列：表已存在时 CREATE 不会加列。加不上说明已有该列，忽略。
            for statement in (
                "ALTER TABLE memory_extraction_state ADD COLUMN event_extracted_message_id INTEGER NOT NULL DEFAULT 0",
                # 每条消息归属的 run：用于按 run 权威终态渲染轮次状态。
                "ALTER TABLE messages ADD COLUMN run_id TEXT",
            ):
                try:
                    self._conn.execute(statement)
                except sqlite3.OperationalError:
                    pass
            # 进程重启后，上次遗留的 running 已是孤儿（无 daemon 继续执行），
            # 统一收口为 cancelled，避免列表 running 残留、前端误判“他端仍在运行”。
            now = time.time()
            self._conn.execute(
                "UPDATE runs SET status = 'cancelled', error = ?, finished_at = ? WHERE status = 'running'",
                ("进程重启，任务中断", now),
            )
            self._conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                if not self._conn.in_transaction:
                    self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        with self._lock:
            cursor = self._conn.execute(sql, params)
            self._conn.commit()
            return cursor

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()):
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()):
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
        self.logger.info("记忆数据库连接已关闭")
