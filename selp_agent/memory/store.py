"""SQLite 记忆存储入口。"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

from ..config import COMMON_PROJECT_DIR, USER_DATA_DIR
from ..logging_utils import get_logger
from .long_term_store import LongTermStore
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
        self.long_term = LongTermStore(self)

        self.logger.info("记忆数据库已初始化: %s", path)

    def _init_tables(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                DROP TABLE IF EXISTS turns;
                DROP TABLE IF EXISTS memory;

                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    memory_scanned_until_message_id INTEGER NOT NULL DEFAULT 0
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
                    created_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id);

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

                CREATE TABLE IF NOT EXISTS long_term_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_type TEXT NOT NULL CHECK(memory_type IN ('user_profile', 'preference', 'interaction_feedback', 'scene_context')),
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags_json TEXT,
                    importance INTEGER NOT NULL DEFAULT 50,
                    last_used_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ltm_type ON long_term_memories(memory_type);

                """
            )
            self._migrate_tables()
            self._conn.commit()

    def _migrate_tables(self) -> None:
        """简单迁移：检测旧表并补充新列"""
        # sessions 表补充扫描指针
        cols = self._conn.execute("PRAGMA table_info(sessions)").fetchall()
        col_names = [c[1] for c in cols]
        if "memory_scanned_until_message_id" not in col_names:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN memory_scanned_until_message_id INTEGER NOT NULL DEFAULT 0"
            )

        # 注：SQLite 不支持 ALTER TABLE ADD CHECK，新数据通过应用层约束

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        with self._lock:
            cursor = self._conn.execute(sql, params)
            self._conn.commit()
            return cursor

    def executemany(self, sql: str, seq_of_params):
        with self._lock:
            self._conn.executemany(sql, seq_of_params)
            self._conn.commit()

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
