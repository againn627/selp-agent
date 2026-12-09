"""子 Agent 的独立会话和消息存储。"""

from __future__ import annotations

import json
import time
from ..ids import new_id
from typing import Any

from ..agent.context import build_context
from ..logging_utils import get_logger
from .live_messages import LiveMessages
from .manager import MemoryManager
import threading


class SubMemory(MemoryManager):
    """使用 sub_sessions/sub_messages，避免子 Agent 污染主会话列表。"""

    def __init__(self, store, project_context=None, parent_session_id: str = "", user_instructions: str = ""):
        self.store = store
        self.live = LiveMessages(self, sub=True)
        self.project_context = project_context
        self.parent_session_id = parent_session_id
        self.user_instructions = user_instructions
        self.logger = get_logger("selp_agent.memory.sub_manager")
        self.on_compact_start = None
        self.on_compact_end = None
        from ..config import COMPACT_THRESHOLD, KEEP_TOKENS
        self.compact_threshold, self.keep_tokens = COMPACT_THRESHOLD, KEEP_TOKENS
        self._compact_lock = threading.Lock()
        self._compact_skipped_turn_id = 0
        self.last_prompt_tokens = 0
        self.on_prompt_tokens = None
        self.tool_registry = None
        self.run_id = None
        self.project_id = getattr(project_context, "project_id", "default")
        self.parent_tool_call_id = None

    def create_session(self, parent_session_id: str, agent_type: str, title: str = "") -> str:
        session_id = new_id()
        now = time.time()
        title = title or f"subagent-{agent_type}-{session_id[:8]}"
        self.store.execute(
            """
            INSERT INTO sub_sessions
                (id, parent_session_id, agent_type, title, status, input_file, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, parent_session_id, agent_type, title, "running", "", now, now),
        )
        return session_id

    def update_status(self, session_id: str, status: str) -> None:
        self.store.execute(
            "UPDATE sub_sessions SET status = ?, updated_at = ? WHERE id = ?",
            (status, time.time(), session_id),
        )

    def begin_call(self, parent_session_id: str, agent_type: str, task: str,
                   tool_call_id: str, agent_id: str | None = None, resume: bool = False) -> str:
        """Claim one agent atomically; a new call appends only its incremental task."""
        with self.store.transaction() as conn:
            if agent_id:
                row = conn.execute("SELECT * FROM sub_sessions WHERE id=? AND parent_session_id=? AND agent_type=?",
                                   (agent_id, parent_session_id, agent_type)).fetchone()
                if not row:
                    raise ValueError("agent_id 不存在，或不属于当前会话及指定类型")
                if row["status"] == "running":
                    raise ValueError("该 Agent 正在执行，请等待完成后再继续")
                call = conn.execute("SELECT * FROM sub_agent_calls WHERE sub_session_id=? AND tool_call_id=?",
                                    (agent_id, tool_call_id)).fetchone()
                if call and not resume:
                    raise ValueError("该调用已存在，不能重复执行")
            else:
                agent_id = self.create_session(parent_session_id, agent_type)
                call = None
            self.update_status(agent_id, "running")
            if call:
                conn.execute("UPDATE sub_agent_calls SET status='running',end_message_id=NULL WHERE sub_session_id=? AND tool_call_id=?",
                             (agent_id, tool_call_id))
            else:
                boundary = conn.execute("SELECT COALESCE(MAX(id),0) FROM sub_messages WHERE sub_session_id=?", (agent_id,)).fetchone()[0]
                conn.execute("UPDATE sub_agent_calls SET end_message_id=? WHERE sub_session_id=? AND end_message_id IS NULL",
                             (boundary, agent_id))
                conn.execute("INSERT INTO sub_agent_calls VALUES (?,?,'running',?,NULL)", (agent_id, tool_call_id, boundary))
                self.record_user_message(agent_id, task)
        return agent_id

    def finish_call(self, agent_id: str, tool_call_id: str, status: str) -> None:
        with self.store.transaction() as conn:
            end = conn.execute("SELECT COALESCE(MAX(id),0) FROM sub_messages WHERE sub_session_id=?", (agent_id,)).fetchone()[0]
            conn.execute("UPDATE sub_agent_calls SET status=?,end_message_id=? WHERE sub_session_id=? AND tool_call_id=?",
                         (status, end, agent_id, tool_call_id))
            self.update_status(agent_id, status)

    def call_info(self, agent_id: str, tool_call_id: str) -> dict:
        row = self.store.fetchone("""SELECT s.agent_type,c.status,c.start_message_id,c.end_message_id
            FROM sub_agent_calls c JOIN sub_sessions s ON s.id=c.sub_session_id
            WHERE c.sub_session_id=? AND c.tool_call_id=?""", (agent_id, tool_call_id))
        return dict(row) if row else {**self.get_session_info(agent_id), "start_message_id": 0, "end_message_id": None}

    @staticmethod
    def copy_calls(conn, old_id: str, new_id: str, tool_call_ids: set[str], until_time: float | None = None) -> dict[int, int]:
        """Fork only the selected calls, remapping their message boundaries."""
        calls = [r for r in conn.execute("SELECT * FROM sub_agent_calls WHERE sub_session_id=? ORDER BY start_message_id", (old_id,))
                 if r["tool_call_id"] in tool_call_ids]
        end = max((r["end_message_id"] for r in calls if r["end_message_id"] is not None), default=None)
        if any(r["end_message_id"] is None for r in calls):
            end = None
        rows = conn.execute("SELECT * FROM sub_messages WHERE sub_session_id=? AND (? IS NULL OR id<=?) AND (? IS NULL OR created_at<=?) ORDER BY id", (old_id, end, end, until_time, until_time)).fetchall()
        remap = {0: 0}
        for row in rows:
            cursor = conn.execute("""INSERT INTO sub_messages
                (sub_session_id,role,kind,content,code,attachments,tool_name,tool_args_json,tool_call_id,created_at,loading)
                VALUES (?,?,?,?,?,?,?,?,?,?,0)""", (new_id, row["role"], row["kind"], row["content"], row["code"], row["attachments"],
                row["tool_name"], row["tool_args_json"], row["tool_call_id"], row["created_at"]))
            remap[row["id"]] = cursor.lastrowid
        for call in calls:
            conn.execute("INSERT INTO sub_agent_calls VALUES (?,?,?,?,?)", (new_id, call["tool_call_id"],
                         "stopped" if call["status"] == "running" or call["end_message_id"] not in remap else call["status"], remap.get(call["start_message_id"], max(remap.values())),
                         remap.get(call["end_message_id"], max(remap.values()))))
        if calls:
            conn.execute("UPDATE sub_sessions SET status=? WHERE id=?", ("stopped" if calls[-1]["status"] == "running" or calls[-1]["end_message_id"] not in remap else calls[-1]["status"], new_id))
        return {old: new for old, new in remap.items() if old > 0}

    def record_user_message(self, session_id: str, content: str) -> int:
        return self._add_message(session_id, "user", "user", content)

    def record_assistant_message(self, session_id: str, content: str, llm: Any | None = None) -> int:
        return self._add_message(session_id, "assistant", "assistant", content)

    def record_thinking(self, session_id: str, content: str) -> int:
        return self._add_message(session_id, "assistant", "thinking", content)

    def record_tool_call(
        self,
        session_id: str,
        name: str,
        args: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> int:
        # 参数只存 tool_args_json；正文留空，与主会话保持一致。
        return self._add_message(
            session_id, "assistant", "tool_call", "",
            tool_name=name, tool_args=args, tool_call_id=tool_call_id,
        )

    def record_tool_result(
        self,
        session_id: str,
        name: str,
        result: str,
        llm: Any | None = None,
        tool_call_id: str | None = None,
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
    ) -> int:
        content = self.format_large_tool_result(session_id, tool_call_id, result)
        return self._add_message(
            session_id, "tool", "tool_result", content,
            tool_name=name, tool_call_id=tool_call_id,
            code=code, attachments=attachments,
        )

    def format_large_tool_result(self, session_id: str, tool_call_id: str | None, result: str) -> str:
        # 阈值对齐搜索工具单页预算（search.py 的 _MAX_PAGE_CHARS = 20000）：
        # 搜索工具正常返回的一页不应在这里被二次截断。
        max_chars = 20_000
        if len(result) <= max_chars:
            return result
        self.logger.info(
            "子 Agent 工具结果已截断: session_id=%s tool_call_id=%s chars=%s",
            session_id, tool_call_id, len(result),
        )
        return (
            f"工具结果过长（共 {len(result)} 字符），仅显示前 {max_chars} 字符。"
            "请缩小路径或搜索模式后重试，不要根据截断结果推断完整文件列表。\n\n"
            + result[:max_chars]
        )

    def get_session_info(self, session_id: str) -> dict[str, str]:
        row = self.store.fetchone("SELECT status, agent_type FROM sub_sessions WHERE id = ?", (session_id,))
        return {"status": str(row["status"]), "agent_type": str(row["agent_type"])} if row else {"status": "error", "agent_type": ""}

    def _active_context(self, session_id):
        return self.store.compactions.current_summary(self.parent_session_id, session_id)

    def _context_directory(self, session_id):
        return self.store.compactions.files.directory(self.parent_session_id, session_id)

    def _recent_context_rows(self, session_id):
        active = self._active_context(session_id)
        return self._clear_old_tool_results(self.get_messages_since(session_id,
            after_message_id=active["source_until_message_id"] if active else 0))

    def _compose_context(self, session_id, system_prompt, recent=None, user_input="", until_message_id=None):
        active = self._active_context(session_id)
        return build_context(system_prompt=system_prompt, user_input=user_input,
            session_summary=active["summary_text"] if active else "",
            summary_path=str(self._context_directory(session_id) / "summary.md"),
            user_instructions=self.user_instructions,
            recent_messages=self._recent_context_rows(session_id) if recent is None else recent,
            until_message_id=until_message_id)

    def get_messages_since(self, session_id: str, after_message_id: int = 0,
                           result_preview: int | None = None, until_message_id: int | None = None) -> list[dict[str, Any]]:
        """取子会话消息。result_preview 只用于展示：给了就只取工具结果前 N 个字符，
        并带出 content_chars 供前端判断是否被截断；模型上下文不传，保持完整。"""
        if result_preview is None:
            rows = self.store.fetchall(
                """
                SELECT id, role, kind, content, code, attachments, tool_name, tool_args_json, tool_call_id, created_at, loading
                FROM sub_messages
                WHERE sub_session_id = ? AND id > ? AND (? IS NULL OR id <= ?)
                ORDER BY id ASC
                """,
                (session_id, after_message_id, until_message_id, until_message_id),
            )
            return [self._row_to_message(row) for row in rows]
        rows = self.store.fetchall(
            """
            SELECT id, role, kind, code, attachments, tool_name, tool_args_json, tool_call_id, created_at, loading,
                   LENGTH(content) AS content_chars,
                   CASE WHEN kind = 'tool_result' THEN SUBSTR(content, 1, ?) ELSE content END AS content
            FROM sub_messages
            WHERE sub_session_id = ? AND id > ? AND (? IS NULL OR id <= ?)
            ORDER BY id ASC
            """,
            (result_preview, session_id, after_message_id, until_message_id, until_message_id),
        )
        return [self._row_to_message(row) for row in rows]

    def _add_message(self, session_id, role, kind, content, **kwargs):
        if kind in ("assistant", "thinking"):
            mid = self.live.final(kind, content)
            if mid is not None:
                return mid
        return self._insert_message(session_id, role, kind, content, **kwargs)

    def _insert_message(
        self,
        session_id: str,
        role: str,
        kind: str,
        content: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
        tool_call_id: str | None = None,
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
        loading: bool = False,
    ) -> int:
        now = time.time()
        with self.store.transaction() as conn:
            cursor = conn.execute(
            """
            INSERT INTO sub_messages
                (sub_session_id, role, kind, content, code, attachments, tool_name, tool_args_json, tool_call_id, created_at, loading)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id, role, kind, content, code,
                json.dumps(attachments or [], ensure_ascii=False),
                tool_name, json.dumps(tool_args or {}, ensure_ascii=False), tool_call_id or "", now, int(loading),
            ),
        )
            self.store.sync.sub_message(conn, int(cursor.lastrowid))
        self.store.sync.notify()
        self.store.execute(
            "UPDATE sub_sessions SET updated_at = ? WHERE id = ?",
            (now, session_id),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _row_to_message(row) -> dict[str, Any]:
        content = row["content"] or ""
        item = {
            "id": row["id"],
            "role": row["role"],
            "kind": row["kind"],
            "content": content,
            "code": row["code"],
            "attachments": json.loads(row["attachments"] or "[]"),
            "tool_name": row["tool_name"],
            "tool_args": json.loads(row["tool_args_json"] or "{}"),
            "tool_call_id": row["tool_call_id"],
            "created_at": row["created_at"],
            "loading": bool(row["loading"]),
        }
        total = row["content_chars"] if "content_chars" in row.keys() else None
        if total is not None and int(total) > len(content):
            item["content_chars"] = int(total)
        return item
