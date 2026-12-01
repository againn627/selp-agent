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
from .usage_store import UsageStore
from .session_sync import SessionSync
from .sync_migration import ATTEMPT_SCHEMA, migrate_session_sync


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
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(messages)")}
        if columns and "attempt_no" not in columns:
            try:
                backup = migrate_session_sync(self._conn, path)
                self.logger.info("会话同步数据迁移完成，原库备份: %s", backup)
            except BaseException:
                self._conn.close()
                raise
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_tables()

        self.projects = ProjectStore(self)
        self.sessions = SessionStore(self)
        self.sync = SessionSync(self)
        # Reconnects surviving a backend restart must observe orphan cancellation.
        with self.transaction() as conn:
            conn.execute("UPDATE messages SET loading=0 WHERE loading=1")
            conn.execute("UPDATE sub_messages SET loading=0 WHERE loading=1")
            conn.execute("UPDATE sub_sessions SET status='stopped' WHERE status='running'")
            conn.execute("DELETE FROM session_sync_state")
            for row in conn.execute("SELECT session_id FROM session_sync_heads").fetchall():
                self.sync.append(conn, row[0], {"type": "reset"})
        self.changes = ChangeStore(self)
        self.summaries = SummaryStore(self)
        self.plans = PlanStore(self)
        self.usage = UsageStore(self)
        self.projects.ensure_default()

        self.logger.info("记忆数据库已初始化: %s", path)

    def _init_tables(self) -> None:
        with self._lock:
            # usage_records 旧结构（run_id UNIQUE、无 scene）迁移：SQLite 不能 ALTER
            # 唯一约束，只能在建新表前把旧数据取出，建表后再灌回。安装版还没有这张表，
            # 不会走到这里。旧行全部归为 chat 场景，owner_key=run_id。
            legacy_usage: list[sqlite3.Row] = []
            try:
                cols = {row[1] for row in self._conn.execute("PRAGMA table_info(usage_records)")}
                if cols and "run_id" in cols and "scene" not in cols:
                    legacy_usage = self._conn.execute("SELECT * FROM usage_records").fetchall()
                    self._conn.execute("DROP TABLE usage_records")
            except sqlite3.OperationalError:
                pass

            self._conn.executescript(
                ATTEMPT_SCHEMA + """
                CREATE TABLE IF NOT EXISTS run_file_baselines (
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    path TEXT NOT NULL, existed INTEGER NOT NULL, data BLOB,
                    PRIMARY KEY(run_id, path)
                );
                CREATE TABLE IF NOT EXISTS session_sync_heads (
                    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS session_sync_events (
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY(session_id, seq)
                );
                CREATE TABLE IF NOT EXISTS session_sync_state (
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    key TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(session_id, key)
                );
                CREATE TABLE IF NOT EXISTS session_commands (
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    request_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    response TEXT NOT NULL,
                    PRIMARY KEY(session_id, request_id)
                );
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

                -- Token 用量账本：一张表按 scene 区分用途；每个 (scene, owner_key)
                -- 一条，多次模型请求累加。scene: chat/sub_agent/title/compact/memory。
                -- run_id 是归属主轮（chat=自己，sub_agent=父 run），汇总和取用户输入都靠它；
                -- 后台任务（title/compact/memory）run_id 可空，不依赖 runs 表。
                CREATE TABLE IF NOT EXISTS usage_records (
                    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                    scene                TEXT NOT NULL DEFAULT 'chat',
                    owner_key            TEXT NOT NULL,
                    run_id               TEXT,
                    session_id           TEXT,
                    project_id           TEXT,
                    provider_id          TEXT,
                    model_id             TEXT,
                    created_at           REAL NOT NULL,
                    prompt_tokens        INTEGER NOT NULL DEFAULT 0,
                    completion_tokens    INTEGER NOT NULL DEFAULT 0,
                    cached_tokens        INTEGER NOT NULL DEFAULT 0,
                    request_count        INTEGER NOT NULL DEFAULT 1,
                    -- 上下文拆分是估算快照，非模型账单；-1 表示未知（仅 chat 有意义）。
                    system_prompt_tokens INTEGER NOT NULL DEFAULT -1,
                    history_tokens       INTEGER NOT NULL DEFAULT -1,
                    tools_tokens         INTEGER NOT NULL DEFAULT -1,
                    input_user_tokens    INTEGER NOT NULL DEFAULT -1,
                    breakdown_estimated  INTEGER NOT NULL DEFAULT 1,
                    status               TEXT NOT NULL DEFAULT 'ok',
                    extra_json           TEXT NOT NULL DEFAULT '{}',
                    UNIQUE(scene, owner_key)
                );
                CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_records(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_usage_session ON usage_records(session_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_usage_model   ON usage_records(model_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_usage_run     ON usage_records(run_id);
                CREATE INDEX IF NOT EXISTS idx_usage_scene   ON usage_records(scene, created_at DESC);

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
                    run_id TEXT,
                    attempt_no INTEGER NOT NULL DEFAULT 1,
                    loading INTEGER NOT NULL DEFAULT 0,
                    client_request_id TEXT,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id);
                CREATE INDEX IF NOT EXISTS idx_messages_run_id ON messages(run_id, id);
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
                    loading INTEGER NOT NULL DEFAULT 0,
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
                    attempt_no INTEGER NOT NULL DEFAULT 1,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS session_models (
                    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
                    model_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_models (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
                    model_json TEXT NOT NULL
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
            if legacy_usage:
                self._conn.executemany(
                    """INSERT INTO usage_records
                       (scene, owner_key, run_id, session_id, project_id, provider_id, model_id,
                        created_at, prompt_tokens, completion_tokens, cached_tokens, request_count,
                        system_prompt_tokens, history_tokens, tools_tokens, input_user_tokens,
                        breakdown_estimated, status, extra_json)
                       VALUES ('chat', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            r["run_id"], r["run_id"], r["session_id"], r["project_id"],
                            r["provider_id"], r["model_id"], r["created_at"],
                            r["prompt_tokens"], r["completion_tokens"], r["cached_tokens"],
                            r["request_count"], r["system_prompt_tokens"], r["history_tokens"],
                            r["tools_tokens"], r["input_user_tokens"], r["breakdown_estimated"],
                            r["status"], r["extra_json"],
                        )
                        for r in legacy_usage
                    ],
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
            self._conn.execute("""INSERT OR IGNORE INTO run_attempts
                (run_id,attempt_no,model_id,status,error,started_at,finished_at)
                SELECT id,attempt_no,model_id,status,error,started_at,finished_at FROM runs""")
            self._conn.execute("UPDATE run_attempts SET status='cancelled', error=?, finished_at=? WHERE status='running'",
                               ("进程重启，任务中断", now))
            self._conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            nested = self._conn.in_transaction
            try:
                if not nested:
                    self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                if not nested:
                    self._conn.commit()
            except Exception:
                if not nested:
                    self._conn.rollback()
                raise

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        with self._lock:
            nested = self._conn.in_transaction
            cursor = self._conn.execute(sql, params)
            if not nested:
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
