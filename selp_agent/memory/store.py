"""SQLite 记忆存储入口。"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

from ..config import COMMON_PROJECT_DIR, USER_DATA_DIR
from ..logging_utils import get_logger
from .plan_store import PlanStore
from .session_store import SessionStore
from .summary_store import SummaryStore


class MemoryStore:
    """统一管理记忆系统的 SQLite 连接、表结构和子存储对象。"""

    def __init__(self, db_path: str | None = None):
        self.logger = get_logger("selp_agent.memory.store")
        if db_path is None:
            db_path = str(COMMON_PROJECT_DIR / "memory.db")
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_tables()

        self.sessions = SessionStore(self)
        self.summaries = SummaryStore(self)
        self.plans = PlanStore(self)

        self.logger.info("记忆数据库已初始化: %s", path)

    def _init_tables(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT,
                    tool_name TEXT,
                    tool_args_json TEXT,
                    tool_call_id TEXT,
                    sub_session_id TEXT,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id);

                CREATE TABLE IF NOT EXISTS sub_sessions (
                    id TEXT PRIMARY KEY,
                    parent_session_id TEXT NOT NULL,
                    agent_type TEXT NOT NULL,
                    title TEXT,
                    status TEXT,
                    input_file TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sub_sessions_parent_id
                    ON sub_sessions(parent_session_id);

                CREATE TABLE IF NOT EXISTS sub_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sub_session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT,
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
                    open_tasks_json TEXT,
                    source_until_message_id INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_session_summaries_session_id
                    ON session_summaries(session_id);

                """
            )
            self._migrate_tables()
            self._conn.commit()

    def _migrate_tables(self) -> None:
        """为已有数据库补充子 Agent 关联字段和表。"""
        message_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(messages)").fetchall()
        }
        if "sub_session_id" not in message_columns:
            self._conn.execute("ALTER TABLE messages ADD COLUMN sub_session_id TEXT")

        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sub_sessions (
                id TEXT PRIMARY KEY,
                parent_session_id TEXT NOT NULL,
                agent_type TEXT NOT NULL,
                title TEXT,
                status TEXT,
                input_file TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sub_sessions_parent_id
                ON sub_sessions(parent_session_id);
            CREATE TABLE IF NOT EXISTS sub_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sub_session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                kind TEXT NOT NULL,
                content TEXT,
                tool_name TEXT,
                tool_args_json TEXT,
                tool_call_id TEXT,
                created_at REAL NOT NULL,
                FOREIGN KEY (sub_session_id) REFERENCES sub_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_sub_messages_session_id
                ON sub_messages(sub_session_id);
            """
        )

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
