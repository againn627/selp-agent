"""会话消息存储。"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from typing import Any

FORK_TITLE_SUFFIX = " · 分支"
FORK_TITLE_MAX_CHARS = 60

# 消息页按“轮”取：一次取最近 5 轮，单页最多 200 条消息兜底。
# 按轮取保证翻页边界落在用户提问上，聊天区一次渲染的是一整段对话而不是半截工具输出。
# 简单问答一屏可能装下不止 5 轮，页数多少不影响渲染正确性：每页都是完整的轮次切片。
TURN_PAGE_TURNS = 5
TURN_PAGE_MAX_MESSAGES = 200
# tool_result 进浏览器前先截断：单条平均 1.2 KB、最大 49 KB，
# 完整内容只留在库里给模型用，界面只按长度提示“已截断，共 N 字符”。
TOOL_RESULT_PREVIEW_CHARS = 2000


def fork_title(title: str) -> str:
    """分支会话标题：原标题加后缀，过长时截断原标题。"""
    base = " ".join((title or "").split()) or "新会话"
    room = FORK_TITLE_MAX_CHARS - len(FORK_TITLE_SUFFIX)
    if len(base) > room:
        base = base[:room - 1].rstrip() + "…"
    return f"{base}{FORK_TITLE_SUFFIX}"


def rewrite_result_paths(content: str, old_dir: str, new_dir: str) -> str:
    """把正文里写死的工具结果目录换成新会话目录（正反斜杠两种写法）。"""
    if not content:
        return content
    for old, new in ((old_dir, new_dir), (old_dir.replace("\\", "/"), new_dir.replace("\\", "/"))):
        content = content.replace(old, new)
    return content


class SessionStore:
    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("session")

    def create_session(self, project_id: str, title: str = "默认会话", model: dict | None = None) -> str:
        session_id = str(uuid.uuid4())
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO sessions (id, project_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                         (session_id, project_id, title, now, now))
            if model is not None:
                conn.execute("INSERT INTO session_models VALUES (?, ?)", (session_id, json.dumps(model)))
        return session_id

    def get_model(self, session_id: str) -> dict | None:
        row = self.db.fetchone("SELECT model_json FROM session_models WHERE session_id=?", (session_id,))
        return json.loads(row["model_json"]) if row else None

    def set_model(self, session_id: str, model: dict) -> None:
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO session_models VALUES (?, ?) ON CONFLICT(session_id) DO UPDATE SET model_json=excluded.model_json",
                         (session_id, json.dumps(model)))
            conn.execute("UPDATE sessions SET context_tokens=NULL, context_tokens_estimated=1 WHERE id=?", (session_id,))

    def touch_session(self, session_id: str) -> None:
        self.db.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (time.time(), session_id),
        )

    def update_context_tokens(self, session_id: str, tokens: int, estimated: bool) -> None:
        self.db.execute(
            "UPDATE sessions SET context_tokens = ?, context_tokens_estimated = ? WHERE id = ?",
            (tokens, int(estimated), session_id),
        )

    def invalidate_context_tokens(self, session_id: str) -> None:
        self.db.execute(
            "UPDATE sessions SET context_tokens = NULL, context_tokens_estimated = 1 WHERE id = ?",
            (session_id,),
        )

    def record_usage(self, session_id: str, prompt_tokens: int, cached_tokens: int | None) -> None:
        """Persist the latest main-agent request, including an unknown cache count."""
        self.db.execute(
            """INSERT INTO session_usage (session_id, prompt_tokens, cached_tokens) VALUES (?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET
                   prompt_tokens = excluded.prompt_tokens, cached_tokens = excluded.cached_tokens""",
            (session_id, prompt_tokens, cached_tokens),
        )

    def get_prompt_tokens(self, session_id: str) -> int:
        """最近一次请求的实测 prompt token 数；没有记录时返回 0。"""
        row = self.db.fetchone(
            "SELECT prompt_tokens FROM session_usage WHERE session_id = ?", (session_id,),
        )
        if not row or not isinstance(row["prompt_tokens"], int):
            return 0
        return row["prompt_tokens"]

    def get_cache_hit_rate(self, session_id: str) -> float | None:
        row = self.db.fetchone(
            "SELECT prompt_tokens, cached_tokens FROM session_usage WHERE session_id = ?", (session_id,),
        )
        if not row or row["cached_tokens"] is None or row["prompt_tokens"] <= 0:
            return None
        return min(1.0, max(0.0, row["cached_tokens"] / row["prompt_tokens"]))

    def move_session(self, session_id: str, project_id: str) -> bool:
        """将会话归属切换到另一个项目，不改动会话消息。"""
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE sessions SET project_id = ? WHERE id = ?",
                (project_id, session_id),
            )
            if cursor.rowcount > 0:
                # Unfinished memory work follows its source session; completed
                # records keep the project where they actually ran.
                conn.execute(
                    "UPDATE memory_jobs SET project_id = ? WHERE session_id = ? AND status IN ('queued', 'running')",
                    (project_id, session_id),
                )
        if cursor.rowcount > 0:
            self.logger.info("移动会话: session_id=%s project_id=%s", session_id, project_id)
        return cursor.rowcount > 0

    def add_message(
        self,
        session_id: str,
        role: str,
        kind: str,
        content: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
        tool_call_id: str | None = None,
        sub_session_id: str | None = None,
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
        event_ids: list[str] | None = None,
        created_at: float | None = None,
        run_id: str | None = None,
        attempt_no: int = 1,
        loading: bool = False,
        client_request_id: str | None = None,
    ) -> int:
        now = time.time() if created_at is None else float(created_at)
        args_json = json.dumps(tool_args or {}, ensure_ascii=False)
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """INSERT INTO messages (
                    session_id, role, kind, content, code, attachments, event_ids,
                    tool_name, tool_args_json, tool_call_id, sub_session_id, created_at,
                    run_id, attempt_no, loading, client_request_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, role, kind, content, code, json.dumps(attachments or [], ensure_ascii=False),
                 json.dumps(event_ids or [], ensure_ascii=False), tool_name, args_json, tool_call_id,
                 sub_session_id, now, run_id, attempt_no, int(loading), client_request_id),
            )
            self.db.sync.message(conn, int(cursor.lastrowid))
        self.db.sync.notify()
        self.touch_session(session_id)
        message_id = int(cursor.lastrowid)
        self.logger.info(
            "写入消息: session_id=%s message_id=%s role=%s kind=%s tool=%s",
            session_id,
            message_id,
            role,
            kind,
            tool_name or "-",
        )
        return message_id

    def get_messages_page(
        self,
        session_id: str,
        turns: int = TURN_PAGE_TURNS,
        max_messages: int = TURN_PAGE_MAX_MESSAGES,
        before_message_id: int | None = None,
        result_preview: int = TOOL_RESULT_PREVIEW_CHARS,
    ) -> tuple[list[dict[str, Any]], bool]:
        """取一页消息：从 before_message_id 往前数指定轮数，返回（消息, 是否还有更早）。

        页内最新消息贴着 before_message_id；如果这几轮的消息超过 max_messages，
        只返回最新的 max_messages 条，剩下的由下一次翻页继续取，不会漏消息。
        """
        turn_sql = "SELECT id FROM messages WHERE session_id = ? AND role = 'user' AND kind = 'user'"
        turn_params: list[Any] = [session_id]
        if before_message_id is not None:
            turn_sql += " AND id < ?"
            turn_params.append(before_message_id)
        turn_sql += " ORDER BY id DESC LIMIT ?"
        turn_params.append(max(1, turns))
        turn_rows = self.db.fetchall(turn_sql, tuple(turn_params))
        # 起点钉在最早那一轮的提问上，页首尽量对齐轮次边界；
        # 还没有任何提问（或点到会话开头之前）时 start_id 为 None，就按普通分页取最新的几条。
        start_id = int(turn_rows[-1]["id"]) if turn_rows else None
        sql = """
            SELECT id, role, kind, code, attachments, event_ids, tool_name, tool_args_json,
                   tool_call_id, sub_session_id, created_at, run_id, attempt_no, loading, client_request_id,
                   LENGTH(content) AS content_chars,
                   CASE WHEN kind = 'tool_result' THEN SUBSTR(content, 1, ?) ELSE content END AS content
            FROM messages
            WHERE session_id = ?
        """
        params: list[Any] = [result_preview, session_id]
        if start_id is not None:
            sql += " AND id >= ?"
            params.append(start_id)
        if before_message_id is not None:
            sql += " AND id < ?"
            params.append(before_message_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max_messages)
        rows = self.db.fetchall(sql, tuple(params))
        messages = [self._row_to_message(row) for row in reversed(rows)]
        if not messages:
            return [], False
        older = self.db.fetchone(
            "SELECT 1 AS found FROM messages WHERE session_id = ? AND id < ? LIMIT 1",
            (session_id, messages[0]["id"]),
        )
        return messages, bool(older)

    def get_messages_after(
        self,
        session_id: str,
        after_message_id: int,
        limit: int = TURN_PAGE_MAX_MESSAGES,
        result_preview: int = TOOL_RESULT_PREVIEW_CHARS,
    ) -> list[dict[str, Any]]:
        """增量拉取：取 id > after_message_id 的消息，按 id 升序，供前端只往尾部拼接。

        与 get_messages_page（按轮往前翻页）正交：这里只按 id 从小到大取新消息，
        不改分页语义。字段裁剪、tool_result 截断与 _row_to_message 保持一致，
        因此返回结构与全量快照完全相同，前端可无差别复用 messagesToBubbles。
        """
        sql = """
            SELECT id, role, kind, code, attachments, event_ids, tool_name, tool_args_json,
                   tool_call_id, sub_session_id, created_at, run_id, attempt_no, loading, client_request_id,
                   LENGTH(content) AS content_chars,
                   CASE WHEN kind = 'tool_result' THEN SUBSTR(content, 1, ?) ELSE content END AS content
            FROM messages
            WHERE session_id = ? AND id > ?
            ORDER BY id ASC
            LIMIT ?
        """
        rows = self.db.fetchall(sql, (result_preview, session_id, after_message_id, max(1, limit)))
        messages = [self._row_to_message(row) for row in rows]
        # 与 get_messages_page 一样，把 tool_result 的 sub_session_id 和完整长度回填到对应 tool_call。
        tool_calls = {
            message.get("tool_call_id"): message
            for message in messages
            if message.get("kind") == "tool_call" and message.get("tool_call_id")
        }
        for message in messages:
            sub_session_id = message.get("sub_session_id")
            if sub_session_id and message.get("kind") == "tool_result":
                call = tool_calls.get(message.get("tool_call_id"))
                if call is not None:
                    call["sub_session_id"] = sub_session_id
                    if message.get("content_chars"):
                        call["tool_result_chars"] = message["content_chars"]
        return messages

    def count_user_messages(self, session_id: str) -> int:
        row = self.db.fetchone(
            """
            SELECT COUNT(*) AS message_count
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            """,
            (session_id,),
        )
        return int(row["message_count"]) if row else 0

    def get_user_turns(self, session_id: str) -> list[dict[str, Any]]:
        """Return a lightweight index of every user turn for navigation."""
        rows = self.db.fetchall(
            """
            SELECT id, content, created_at
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            ORDER BY id ASC
            """,
            (session_id,),
        )
        return [
            {
                "id": row["id"],
                "content": str(row["content"] or "")[:200],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, project_id, title, created_at, updated_at, context_tokens, context_tokens_estimated
            FROM sessions
            WHERE id = ?
            """,
            (session_id,),
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "context_tokens": row["context_tokens"],
            "context_tokens_estimated": bool(row["context_tokens_estimated"]),
        }

    def get_first_user_message(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at, run_id, attempt_no, loading, client_request_id
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            ORDER BY id ASC
            LIMIT 1
            """,
            (session_id,),
        )
        return self._row_to_message(row) if row else None

    def get_last_user_message(self, session_id: str) -> dict[str, Any] | None:
        """取最近一条用户消息：重试要沿用它作为这一轮的起点。"""
        row = self.db.fetchone(
            """
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at, run_id, attempt_no, loading, client_request_id
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind = 'user'
            ORDER BY id DESC
            LIMIT 1
            """,
            (session_id,),
        )
        return self._row_to_message(row) if row else None

    def get_runs(self, session_id: str) -> list[dict[str, Any]]:
        """取会话下所有 run 的权威终态，按开始时间升序。数据来自 runs 表，重启后仍在。"""
        rows = self.db.fetchall(
            """
            SELECT id, status, error, started_at, finished_at, attempt_no
            FROM runs
            WHERE session_id = ?
            ORDER BY started_at ASC
            """,
            (session_id,),
        )
        return [
            {
                "id": row["id"],
                "status": row["status"],
                "error": row["error"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "attempt_no": row["attempt_no"],
            }
            for row in rows
        ]

    def running_session_ids(self) -> set[str]:
        """库里仍处于 running 的会话集合（与内存 active 取并集，防时序差/残留）。"""
        rows = self.db.fetchall(
            "SELECT DISTINCT session_id FROM runs WHERE status = 'running'"
        )
        return {row["session_id"] for row in rows}

    def get_last_message_kind(self, session_id: str) -> str | None:
        """最后一条消息的 kind：kind='error' 表示这轮以执行失败结束，可以重试。"""
        row = self.db.fetchone(
            """
            SELECT kind FROM messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (session_id,),
        )
        return row["kind"] if row else None

    def drop_last_error_message(self, session_id: str) -> int | None:
        """删掉末尾的失败提示（kind='error'）。

        它只是界面提示，不进模型上下文也不进摘要；重试这一轮时一并撤掉，
        否则重试成功后界面还会挂着“执行失败”。重试再失败会重新落一条。
        """
        row = self.db.fetchone(
            """
            SELECT id, kind FROM messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (session_id,),
        )
        if not row or row["kind"] != "error":
            return None
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM messages WHERE id = ?", (row["id"],))
            self.db.sync.append(conn, session_id, {"type": "message.delete", "message_id": row["id"]})
        self.db.sync.notify()
        self.logger.info("重试前撤掉失败提示: session_id=%s message_id=%s", session_id, row["id"])
        return int(row["id"])

    def rewind_latest_user_message(
        self,
        session_id: str,
        message_id: int,
        allowed_tools: set[str],
    ) -> str:
        """Delete the latest read-only turn and return its user message text."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT id, content FROM messages
                WHERE session_id = ? AND id = ? AND kind = 'user'
                """,
                (session_id, message_id),
            ).fetchone()
            latest = conn.execute(
                """
                SELECT MAX(id) AS id FROM messages
                WHERE session_id = ? AND kind = 'user'
                """,
                (session_id,),
            ).fetchone()
            if not row or not latest or latest["id"] != message_id:
                raise ValueError("只能重新编辑最后一条用户消息")

            summary = conn.execute(
                """
                SELECT MAX(source_until_message_id) AS boundary FROM session_summaries
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
            # 任一版本摘要边界覆盖到该消息（含被新版本取代的旧版）都不能重新编辑
            if summary and (summary["boundary"] or 0) >= message_id:
                raise ValueError("该消息已进入历史摘要，不能重新编辑")

            tools = {
                item["tool_name"]
                for item in conn.execute(
                    """
                    SELECT DISTINCT tool_name FROM messages
                    WHERE session_id = ? AND id > ? AND kind = 'tool_call'
                    """,
                    (session_id, message_id),
                ).fetchall()
                if item["tool_name"]
            }
            if not tools.issubset(allowed_tools):
                raise ValueError("该轮对话执行过可能修改状态的工具，不能重新编辑")

            sub_session_ids = [
                item["sub_session_id"]
                for item in conn.execute(
                    """
                    SELECT DISTINCT sub_session_id FROM messages
                    WHERE session_id = ? AND id >= ? AND sub_session_id IS NOT NULL
                    """,
                    (session_id, message_id),
                ).fetchall()
            ]
            conn.execute(
                "DELETE FROM messages WHERE session_id = ? AND id >= ?",
                (session_id, message_id),
            )
            conn.executemany(
                "DELETE FROM sub_sessions WHERE id = ?",
                [(sub_session_id,) for sub_session_id in sub_session_ids],
            )
            conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (time.time(), session_id),
            )
            removed_run_ids = [item["id"] for item in conn.execute(
                "SELECT id FROM runs WHERE session_id=? AND id NOT IN (SELECT run_id FROM messages WHERE session_id=? AND run_id IS NOT NULL)",
                (session_id, session_id),
            ).fetchall()]
            conn.execute("DELETE FROM runs WHERE session_id=? AND id NOT IN (SELECT run_id FROM messages WHERE session_id=? AND run_id IS NOT NULL)", (session_id, session_id))
            self.db.sync.append(conn, session_id, {
                "type": "history.rewound", "from_message_id": message_id,
                "removed_run_ids": removed_run_ids,
            })
        self.db.sync.notify()
        self.logger.info("回退最后一轮消息: session_id=%s message_id=%s", session_id, message_id)
        return row["content"] or ""

    def fork_session(self, session_id: str, message_id: int) -> dict[str, Any]:
        """以某条消息为分支点新建会话，复制会话开头到该消息的全部内容。

        分支点之后的消息、计划、变更记录和 token 统计都不复制；摘要从版本历史
        里选「边界 <= 分支点」的最大一版随消息一起复制，并把边界映射成新消息 ID。

        为什么必须要求「边界 <= 分支点」：
        - 摘要的语义是「覆盖 [1, 边界] 的压缩结果」。如果拿来一份边界 > 分支点的摘要，
          它里面就包含了分支点之后的内容（另一条支线上发生的事），带过去就是脏的。
        - 丢弃摘要的代价很重：复制的原文全部失去压缩，新会话会按原重建整份上下文。
          实例：源会话 63b92310 分支点 94607，过去只保留最新一版时，
          只有边界 98718 这一版（> 94607），只能丢弃，4106 条（206 万 token）全量进上下文。
        - session_summaries 改为追加式保留每一版后，边界落在分支点之前的旧版
          总能取到，不再需要丢弃。
        """
        source = self.get_session(session_id)
        if not source:
            raise ValueError("会话不存在")
        rows = self.db.fetchall(
            """
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name,
                   tool_args_json, tool_call_id, sub_session_id, created_at, run_id, attempt_no, loading, client_request_id
            FROM messages
            WHERE session_id = ? AND id <= ?
            ORDER BY id
            """,
            (session_id, message_id),
        )
        if not rows or int(rows[-1]["id"]) != message_id:
            raise ValueError("分支点必须是该会话中的消息")

        new_session_id = str(uuid.uuid4())
        title = fork_title(source["title"])
        now = time.time()
        # 与 MemoryManager 写入大结果时用的是同一个目录（默认 USER_DATA_DIR/tool_results）。
        root = self.db.tool_results_dir
        old_dir, new_dir = root / session_id, root / new_session_id
        old_path, new_path = str(old_dir), str(new_dir)
        sub_map = {
            row["sub_session_id"]: str(uuid.uuid4())
            for row in rows
            if row["sub_session_id"]
        }

        created_dir = False
        try:
            call_ids = {row["tool_call_id"] for row in rows if row["tool_call_id"]}
            copied_files = 0
            if old_dir.is_dir() and call_ids:
                new_dir.mkdir(parents=True, exist_ok=True)
                created_dir = True
                for call_id in call_ids:
                    name = f"{call_id}.txt"
                    if (old_dir / name).is_file():
                        shutil.copy2(old_dir / name, new_dir / name)
                        copied_files += 1

            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO sessions (id, project_id, title, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (new_session_id, source["project_id"], title, now, now),
                )
                conn.execute("INSERT INTO session_models SELECT ?, model_json FROM session_models WHERE session_id=?", (new_session_id, session_id))
                for old_sub, new_sub in sub_map.items():
                    info = conn.execute(
                        "SELECT agent_type, title, status, input_file, created_at, updated_at FROM sub_sessions WHERE id = ?",
                        (old_sub,),
                    ).fetchone()
                    if not info:
                        continue
                    conn.execute(
                        """
                        INSERT INTO sub_sessions
                            (id, parent_session_id, agent_type, title, status, input_file, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (new_sub, new_session_id, info["agent_type"], info["title"], "stopped" if info["status"] == "running" else info["status"],
                         info["input_file"], info["created_at"], info["updated_at"]),
                    )
                    conn.execute(
                        """
                        INSERT INTO sub_messages
                            (sub_session_id, role, kind, content, code, attachments, tool_name,
                             tool_args_json, tool_call_id, created_at)
                        SELECT ?, role, kind, content, code, attachments, tool_name,
                               tool_args_json, tool_call_id, created_at
                        FROM sub_messages WHERE sub_session_id = ? ORDER BY id
                        """,
                        (new_sub, old_sub),
                    )

                run_map = {}
                for row in rows:
                    old_run = row["run_id"]
                    if old_run and old_run not in run_map:
                        new_run = uuid.uuid4().hex
                        run_map[old_run] = new_run
                        conn.execute("""INSERT INTO runs(id, project_id, session_id, model_id, status, error, started_at, finished_at, attempt_no)
                            SELECT ?, project_id, ?, model_id, CASE WHEN status='running' THEN 'cancelled' ELSE status END,
                            error, started_at, COALESCE(finished_at, ?), attempt_no FROM runs WHERE id=?""", (new_run, new_session_id, now, old_run))
                        conn.execute("INSERT INTO run_models SELECT ?, model_json FROM run_models WHERE run_id=?", (new_run, old_run))
                id_map: dict[int, int] = {}
                for row in rows:
                    cursor = conn.execute(
                        """
                        INSERT INTO messages (
                            session_id, role, kind, content, code, attachments, event_ids,
                            tool_name, tool_args_json, tool_call_id, sub_session_id, created_at, run_id, attempt_no
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_session_id, row["role"], row["kind"],
                            rewrite_result_paths(row["content"] or "", old_path, new_path),
                            row["code"], row["attachments"], row["event_ids"], row["tool_name"],
                            row["tool_args_json"], row["tool_call_id"],
                            sub_map.get(row["sub_session_id"]), row["created_at"], run_map.get(row["run_id"]), row["attempt_no"],
                        ),
                    )
                    id_map[int(row["id"])] = int(cursor.lastrowid)
                last_id = id_map[message_id]
                for old_run, new_run in run_map.items():
                    copied = [item for item in rows if item["run_id"] == old_run]
                    full_end = conn.execute("SELECT MAX(id) FROM messages WHERE session_id=? AND run_id=?", (session_id, old_run)).fetchone()[0]
                    if copied[-1]["id"] < full_end:
                        conn.execute("UPDATE runs SET status='cancelled', finished_at=? WHERE id=?", (copied[-1]["created_at"], new_run))

                # 从版本历史选「边界 <= 分支点」的最大一版；边界更大的版本包含
                # 分支点之后的内容，不能带过去。
                summary = conn.execute(
                    """
                    SELECT summary_text, source_until_message_id
                    FROM session_summaries
                    WHERE session_id = ? AND source_until_message_id <= ?
                    ORDER BY source_until_message_id DESC, id DESC
                    LIMIT 1
                    """,
                    (session_id, message_id),
                ).fetchone()
                if summary and 0 < summary["source_until_message_id"] <= message_id:
                    # 边界映射成新会话里对应的新消息 id。映射不到（说明边界那条没被复制）则保持 0，
                    # 宁可新会话没有摘要，也不能写入一个指向复制范围以外的边界。
                    boundary = max(
                        (new for old, new in id_map.items() if old <= summary["source_until_message_id"]),
                        default=0,
                    )
                    if boundary:
                        conn.execute(
                            """
                            INSERT INTO session_summaries
                                (session_id, summary_text, source_until_message_id, created_at)
                            VALUES (?, ?, ?, ?)
                            """,
                            (new_session_id, summary["summary_text"], boundary, now),
                        )

                # 复制范围内的历史已经由原会话提取过，新会话从末尾继续，避免重复提取。
                conn.execute(
                    """
                    INSERT INTO memory_extraction_state (session_id, last_extracted_message_id)
                    VALUES (?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        last_extracted_message_id = excluded.last_extracted_message_id
                    """,
                    (new_session_id, last_id),
                )
                # 分支来源：新会话的事件都记在新会话 id 上，原会话那些步骤只能沿这条
                # 记录回去取；分支点用原会话的消息 id，事件里的区间也是原会话的。
                conn.execute(
                    """
                    INSERT INTO memory_job_state(key, value) VALUES(?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (f"fork_from:{new_session_id}",
                     json.dumps({"session_id": session_id, "message_id": message_id}, ensure_ascii=False)),
                )
        except Exception:
            if created_dir:
                shutil.rmtree(new_dir, ignore_errors=True)
            raise

        self.logger.info(
            "分支会话: source=%s new=%s branch_message=%s messages=%s sub_sessions=%s files=%s",
            session_id,
            new_session_id,
            message_id,
            len(rows),
            len(sub_map),
            copied_files,
        )
        return {
            "id": new_session_id,
            "project_id": source["project_id"],
            "title": title,
            "message_count": len(rows),
        }

    def update_default_title(self, session_id: str, title: str) -> bool:
        cursor = self.db.execute(
            """
            UPDATE sessions
            SET title = ?, updated_at = ?
            WHERE id = ? AND (title IN ('默认会话', '新会话') OR TRIM(title) = '')
            """,
            (title, time.time(), session_id),
        )
        updated = cursor.rowcount > 0
        if updated:
            self.logger.info("生成会话标题: session_id=%s title=%s", session_id, title)
        return updated

    def update_title(self, session_id: str, title: str) -> None:
        self.db.execute(
            "UPDATE sessions SET title = ? WHERE id = ?",
            (title, session_id),
        )
        self.logger.info("更新会话标题: session_id=%s title=%s", session_id, title)

    def get_last_session(self) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, project_id, title, created_at, updated_at, context_tokens, context_tokens_estimated
            FROM sessions
            WHERE archived_at IS NULL
            ORDER BY COALESCE((SELECT m.created_at FROM messages m
                               WHERE m.session_id = sessions.id ORDER BY m.id DESC LIMIT 1),
                              updated_at) DESC
            LIMIT 1
            """,
        )
        if not row:
            return None
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "context_tokens": row["context_tokens"],
            "context_tokens_estimated": bool(row["context_tokens_estimated"]),
        }

    def delete_session(self, session_id: str) -> bool:
        cursor = self.db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.logger.info("删除会话: session_id=%s", session_id)
        return cursor.rowcount > 0

    def set_archived(self, session_id: str, archived: bool) -> bool:
        now = time.time()
        cursor = self.db.execute(
            "UPDATE sessions SET archived_at = ?, updated_at = ? WHERE id = ?",
            (now if archived else None, now, session_id),
        )
        return cursor.rowcount > 0

    def get_messages_since(
        self,
        session_id: str,
        after_message_id: int = 0,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at, run_id, attempt_no, loading, client_request_id
            FROM messages
            WHERE session_id = ? AND id > ?
            ORDER BY id ASC
        """
        params: tuple[Any, ...] = (session_id, after_message_id)
        if limit:
            sql += " LIMIT ?"
            params = (session_id, after_message_id, limit)
        rows = self.db.fetchall(sql, params)
        return [self._row_to_message(row) for row in rows]

    def get_user_messages(
        self,
        session_id: str,
        until_message_id: int = 0,
    ) -> list[dict[str, Any]]:
        """取会话内全部用户原话（含补充），用于压缩后原文回放。

        until_message_id 为 0 表示不限；否则只取该消息及之前的。
        只要用户亲手输入的内容，不含 thinking、工具调用和工具输出。
        """
        sql = """
            SELECT id, role, kind, content, code, attachments, event_ids, tool_name, tool_args_json, tool_call_id, sub_session_id, created_at, run_id, attempt_no, loading, client_request_id
            FROM messages
            WHERE session_id = ? AND role = 'user' AND kind IN ('user', 'supplement')
        """
        params: list[Any] = [session_id]
        if until_message_id > 0:
            sql += " AND id <= ?"
            params.append(until_message_id)
        sql += " ORDER BY id ASC"
        rows = self.db.fetchall(sql, tuple(params))
        return [self._row_to_message(row) for row in rows]

    def list_sessions(self, limit: int = 100, project_id: str | None = None, archived: bool | None = False) -> list[dict[str, Any]]:
        conditions = []
        params: list[Any] = []
        if project_id:
            conditions.append("s.project_id = ?")
            params.append(project_id)
        if archived is not None:
            conditions.append("s.archived_at IS NOT NULL" if archived else "s.archived_at IS NULL")
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        params.append(limit)
        rows = self.db.fetchall(
            f"""
            SELECT s.id, s.project_id, s.title, s.created_at, s.updated_at, s.archived_at,
                   s.context_tokens, s.context_tokens_estimated,
                   COALESCE((SELECT m.created_at FROM messages m
                             WHERE m.session_id = s.id ORDER BY m.id DESC LIMIT 1), s.created_at)
                   AS last_message_at,
                   (SELECT substr(content, 1, 500) FROM messages
                    WHERE session_id = s.id AND role = 'user' AND kind = 'user'
                    ORDER BY id ASC LIMIT 1) AS preview
            FROM sessions s
            {where}
            ORDER BY {'s.archived_at' if archived else 'last_message_at'} DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [
            {
                "id": row["id"],
                "project_id": row["project_id"],
                "title": row["title"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "last_message_at": row["last_message_at"],
                "archived_at": row["archived_at"],
                "preview": row["preview"] or "",
                "context_tokens": row["context_tokens"],
                "context_tokens_estimated": bool(row["context_tokens_estimated"]),
            }
            for row in rows
        ]

    def list_archived_sessions(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT s.id, s.project_id, s.title, s.created_at, s.updated_at, s.archived_at,
                   COALESCE((SELECT m.created_at FROM messages m
                             WHERE m.session_id = s.id ORDER BY m.id DESC LIMIT 1), s.created_at)
                   AS last_message_at
            FROM sessions s
            WHERE s.archived_at IS NOT NULL
            ORDER BY s.archived_at DESC
            """
        )
        return [dict(row) for row in rows]

    def _row_to_message(self, row) -> dict[str, Any]:
        content = row["content"] or ""
        item = {
            "id": row["id"],
            "role": row["role"],
            "kind": row["kind"],
            "content": content,
            "code": row["code"],
            "attachments": json.loads(row["attachments"] or "[]"),
            "event_ids": json.loads(row["event_ids"] or "[]"),
            "tool_name": row["tool_name"],
            "tool_args": json.loads(row["tool_args_json"] or "{}"),
            "tool_call_id": row["tool_call_id"],
            "sub_session_id": row["sub_session_id"],
            "created_at": row["created_at"],
            "run_id": row["run_id"] if "run_id" in row.keys() else None,
            "attempt_no": row["attempt_no"],
            "loading": bool(row["loading"]),
            "client_request_id": row["client_request_id"],
        }
        # content_chars 是库里的完整字符数；正文被截断时它大于实际返回长度，
        # 前端凭这一个字段判断“要不要给查看完整内容的入口”，不自己再截一次。
        total = row["content_chars"] if "content_chars" in row.keys() else None
        if total is not None and int(total) > len(content):
            item["content_chars"] = int(total)
        return item
