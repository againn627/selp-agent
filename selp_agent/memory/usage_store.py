"""Token 用量账本：一张表按 scene 区分用途，每个 (scene, owner_key) 一条账。

scene 取值：
- chat       主对话一轮（run_id = 自己）
- sub_agent  主轮内子 Agent（explore 探索 / history 历史汇总），run_id = 父 run，
             按 extra.kind 细分类型，单独成条便于分析
- title      会话标题生成（后台，无 run_id）
- compact    上下文压缩摘要（后台，无 run_id）

同一 (scene, owner_key) 多次模型请求 token 累加；上下文拆分是快照，取最近一次。
run_id 是归属主轮：汇总一轮消耗时 = chat 记录 + 所有 run_id 相同的 sub_agent 记录。
"""

from __future__ import annotations

import json
from typing import Any

SCENES = ("chat", "sub_agent", "title", "compact")


class UsageStore:
    """用量明细的读写与聚合。"""

    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("usage")

    def record(
        self,
        run_id: str | None,
        session_id: str | None,
        project_id: str | None,
        provider_id: str | None,
        model_id: str | None,
        started_at: float,
        prompt_tokens: int,
        cached_tokens: int | None = None,
        completion_tokens: int = 0,
        system_prompt_tokens: int | None = None,
        history_tokens: int | None = None,
        tools_tokens: int | None = None,
        input_user_tokens: int | None = None,
        status: str = "ok",
        extra: dict[str, Any] | None = None,
        scene: str = "chat",
        owner_key: str | None = None,
    ) -> None:
        """记一笔 usage：token 累加，拆分快照取最近一次。

        owner_key 缺省用 run_id；无 run 的后台任务必须显式给 owner_key。
        """
        cached = cached_tokens if isinstance(cached_tokens, int) and cached_tokens >= 0 else 0
        key = owner_key or run_id or ""
        if not key:
            self.logger.warning("用量记录缺少 owner_key，跳过: scene=%s", scene)
            return
        scene = scene if scene in SCENES else "chat"

        def snap(value: int | None) -> int:
            """未知拆分统一存 -1（NOT NULL 列不能存 None）。"""
            return value if isinstance(value, int) and value >= 0 else -1

        extra_json = json.dumps(extra or {}, ensure_ascii=False)
        self.db.execute(
            """
            INSERT INTO usage_records (
                scene, owner_key, run_id, session_id, project_id, provider_id, model_id,
                created_at, prompt_tokens, completion_tokens, cached_tokens, request_count,
                system_prompt_tokens, history_tokens, tools_tokens, input_user_tokens,
                breakdown_estimated, status, extra_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(scene, owner_key) DO UPDATE SET
                prompt_tokens        = usage_records.prompt_tokens + excluded.prompt_tokens,
                completion_tokens    = usage_records.completion_tokens + excluded.completion_tokens,
                cached_tokens        = usage_records.cached_tokens + excluded.cached_tokens,
                request_count        = usage_records.request_count + 1,
                run_id               = COALESCE(excluded.run_id, usage_records.run_id),
                session_id           = COALESCE(excluded.session_id, usage_records.session_id),
                status               = excluded.status,
                extra_json           = excluded.extra_json,
                system_prompt_tokens = CASE WHEN excluded.system_prompt_tokens >= 0 THEN excluded.system_prompt_tokens ELSE usage_records.system_prompt_tokens END,
                history_tokens       = CASE WHEN excluded.history_tokens >= 0 THEN excluded.history_tokens ELSE usage_records.history_tokens END,
                tools_tokens         = CASE WHEN excluded.tools_tokens >= 0 THEN excluded.tools_tokens ELSE usage_records.tools_tokens END,
                input_user_tokens    = CASE WHEN excluded.input_user_tokens >= 0 THEN excluded.input_user_tokens ELSE usage_records.input_user_tokens END
            """,
            (
                scene, key, run_id, session_id, project_id, provider_id, model_id, started_at,
                int(prompt_tokens), int(completion_tokens or 0), cached,
                snap(system_prompt_tokens), snap(history_tokens), snap(tools_tokens), snap(input_user_tokens),
                status, extra_json,
            ),
        )

    @staticmethod
    def _row(row) -> dict[str, Any] | None:
        if not row:
            return None
        d = dict(row)
        try:
            d["extra"] = json.loads(d.get("extra_json") or "{}")
        except (ValueError, TypeError):
            d["extra"] = {}
        d.pop("extra_json", None)
        return d

    # ── 查询 ──────────────────────────────────────────────

    def get_by_runs(self, run_ids: list[str]) -> dict[str, dict[str, Any]]:
        """批量取主对话账，供历史消息按 run_id 挂每轮图标（只取 chat 场景）。"""
        ids = [rid for rid in run_ids if isinstance(rid, str) and rid]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        rows = self.db.fetchall(
            f"SELECT * FROM usage_records WHERE scene='chat' AND run_id IN ({placeholders}) ORDER BY created_at, id", tuple(ids)
        )
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            record = self._row(row)
            previous = grouped.get(row["run_id"])
            if previous:
                for field in ("prompt_tokens", "completion_tokens", "cached_tokens", "request_count"):
                    record[field] = (record.get(field) or 0) + (previous.get(field) or 0)
                for field in ("system_prompt_tokens", "history_tokens", "tools_tokens", "input_user_tokens"):
                    if record.get(field, -1) < 0:
                        record[field] = previous.get(field, -1)
            grouped[row["run_id"]] = record
        return grouped

    def get_run_scenes(self, run_id: str) -> list[dict[str, Any]]:
        """取一轮归属的所有场景账（chat + sub_agent），供展开看子 Agent 消耗。"""
        if not run_id:
            return []
        rows = self.db.fetchall(
            "SELECT * FROM usage_records WHERE run_id = ? ORDER BY created_at ASC, id ASC",
            (run_id,),
        )
        return [self._row(r) for r in rows]  # type: ignore[misc]

    def get_run_total(self, run_id: str) -> dict[str, int]:
        """一轮总消耗 = chat + 归属该 run 的 sub_agent。"""
        row = self.db.fetchone(
            """SELECT COALESCE(SUM(prompt_tokens), 0)     AS prompt_tokens,
                      COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                      COALESCE(SUM(cached_tokens), 0)     AS cached_tokens
               FROM usage_records WHERE run_id = ?""",
            (run_id,),
        )
        d = dict(row) if row else {}
        return {
            "prompt_tokens": int(d.get("prompt_tokens") or 0),
            "completion_tokens": int(d.get("completion_tokens") or 0),
            "cached_tokens": int(d.get("cached_tokens") or 0),
        }

    def get_session_summary(self, session_id: str) -> dict[str, Any]:
        """会话级汇总：所有场景累计 + 最近一轮（底部 hover）。"""
        totals = self.db.fetchone(
            """SELECT COALESCE(SUM(prompt_tokens), 0)     AS prompt_tokens,
                      COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                      COALESCE(SUM(cached_tokens), 0)     AS cached_tokens,
                      COUNT(DISTINCT CASE WHEN scene='chat' THEN COALESCE(run_id,owner_key) END) AS rounds
               FROM usage_records WHERE session_id = ?""",
            (session_id,),
        )
        latest = self.db.fetchone(
            "SELECT * FROM usage_records WHERE session_id = ? AND scene='chat' ORDER BY created_at DESC, id DESC LIMIT 1",
            (session_id,),
        )
        t = dict(totals) if totals else {}
        return {
            "prompt_tokens": int(t.get("prompt_tokens") or 0),
            "completion_tokens": int(t.get("completion_tokens") or 0),
            "cached_tokens": int(t.get("cached_tokens") or 0),
            "rounds": int(t.get("rounds") or 0),
            "latest": self.get_by_runs([latest["run_id"]]).get(latest["run_id"]) if latest and latest["run_id"] else self._row(latest),
        }

    def _scene_clause(self, scene: str | None, params: list[Any]) -> str:
        if scene and scene in SCENES:
            params.append(scene)
            return " AND scene = ?"
        return ""

    def daily(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        project_id: str | None = None,
        model_id: str | None = None,
        scene: str | None = None,
    ) -> list[dict[str, Any]]:
        """按本地日聚合（所有场景），date_from/date_to 为 YYYY-MM-DD，闭区间。"""
        where: list[str] = []
        params: list[Any] = []
        if date_from:
            where.append("date(created_at, 'unixepoch', 'localtime') >= ?")
            params.append(date_from)
        if date_to:
            where.append("date(created_at, 'unixepoch', 'localtime') <= ?")
            params.append(date_to)
        if project_id:
            where.append("project_id = ?")
            params.append(project_id)
        if model_id:
            where.append("model_id = ?")
            params.append(model_id)
        if scene and scene in SCENES:
            where.append("scene = ?")
            params.append(scene)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self.db.fetchall(
            f"""
            SELECT date(created_at, 'unixepoch', 'localtime') AS day,
                   SUM(prompt_tokens)     AS prompt_tokens,
                   SUM(completion_tokens) AS completion_tokens,
                   SUM(cached_tokens)     AS cached_tokens,
                   SUM(CASE WHEN scene='chat' THEN 1 ELSE 0 END) AS rounds,
                   SUM(CASE WHEN scene='chat' THEN prompt_tokens + completion_tokens ELSE 0 END) AS chat_tokens,
                   SUM(CASE WHEN scene='sub_agent' THEN prompt_tokens + completion_tokens ELSE 0 END) AS sub_agent_tokens,
                   SUM(CASE WHEN scene='title' THEN prompt_tokens + completion_tokens ELSE 0 END) AS title_tokens,
                   SUM(CASE WHEN scene='compact' THEN prompt_tokens + completion_tokens ELSE 0 END) AS compact_tokens
            FROM usage_records
            {clause}
            GROUP BY day ORDER BY day DESC
            """,
            tuple(params),
        )
        days = []
        for row in rows:
            day = dict(row)
            day["scenes"] = {name: int(day.pop(f"{name}_tokens") or 0) for name in SCENES}
            days.append(day)
        return days

    def by_session(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        project_id: str | None = None,
        model_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """按会话分组的用量（带标题），明细第一级；rounds 只数 chat 场景。"""
        where: list[str] = []
        params: list[Any] = []
        if date_from:
            where.append("date(u.created_at, 'unixepoch', 'localtime') >= ?")
            params.append(date_from)
        if date_to:
            where.append("date(u.created_at, 'unixepoch', 'localtime') <= ?")
            params.append(date_to)
        if project_id:
            where.append("u.project_id = ?")
            params.append(project_id)
        if model_id:
            where.append("u.model_id = ?")
            params.append(model_id)
        where.append("u.session_id IS NOT NULL")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self.db.fetchall(
            f"""
            SELECT u.session_id,
                   s.title AS session_title,
                   SUM(u.prompt_tokens)     AS prompt_tokens,
                   SUM(u.completion_tokens) AS completion_tokens,
                   SUM(u.cached_tokens)     AS cached_tokens,
                   SUM(CASE WHEN u.scene='chat' THEN 1 ELSE 0 END) AS rounds,
                   MAX(u.created_at)        AS last_at
            FROM usage_records u
            LEFT JOIN sessions s ON s.id = u.session_id
            {clause}
            GROUP BY u.session_id
            ORDER BY last_at DESC
            """,
            tuple(params),
        )
        return [dict(row) for row in rows]

    def scene_breakdown(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        project_id: str | None = None,
        model_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """按场景聚合 token，供「哪一块最费」分析。"""
        where: list[str] = []
        params: list[Any] = []
        if date_from:
            where.append("date(created_at, 'unixepoch', 'localtime') >= ?")
            params.append(date_from)
        if date_to:
            where.append("date(created_at, 'unixepoch', 'localtime') <= ?")
            params.append(date_to)
        if project_id:
            where.append("project_id = ?")
            params.append(project_id)
        if model_id:
            where.append("model_id = ?")
            params.append(model_id)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self.db.fetchall(
            f"""
            SELECT scene,
                   SUM(prompt_tokens)     AS prompt_tokens,
                   SUM(completion_tokens) AS completion_tokens,
                   SUM(cached_tokens)     AS cached_tokens,
                   COUNT(*)               AS count
            FROM usage_records
            {clause}
            GROUP BY scene ORDER BY (SUM(prompt_tokens) + SUM(completion_tokens)) DESC
            """,
            tuple(params),
        )
        return [dict(row) for row in rows]

    def records(
        self,
        day: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        model_id: str | None = None,
        scene: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        page: int = 1,
        page_size: int = 200,
    ) -> dict[str, Any]:
        """用量明细（分页），附带会话标题和用户输入，供两级下钻展示。"""
        where: list[str] = []
        params: list[Any] = []
        if day:
            where.append("date(u.created_at, 'unixepoch', 'localtime') = ?")
            params.append(day)
        if date_from:
            where.append("date(u.created_at, 'unixepoch', 'localtime') >= ?")
            params.append(date_from)
        if date_to:
            where.append("date(u.created_at, 'unixepoch', 'localtime') <= ?")
            params.append(date_to)
        if session_id:
            where.append("u.session_id = ?")
            params.append(session_id)
        if project_id:
            where.append("u.project_id = ?")
            params.append(project_id)
        if model_id:
            where.append("u.model_id = ?")
            params.append(model_id)
        if scene and scene in SCENES:
            where.append("u.scene = ?")
            params.append(scene)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        total = self.db.fetchone(f"SELECT COUNT(*) AS n FROM usage_records u {clause}", tuple(params))
        size = max(1, min(500, int(page_size)))
        offset = max(0, (int(page) - 1) * size)
        rows = self.db.fetchall(
            f"""
            SELECT u.*,
                   s.title AS session_title,
                   (SELECT m.content FROM messages m
                    WHERE m.run_id = u.run_id AND m.role='user' AND m.kind='user'
                    ORDER BY m.id ASC LIMIT 1) AS user_input
            FROM usage_records u
            LEFT JOIN sessions s ON s.id = u.session_id
            {clause}
            ORDER BY u.created_at DESC, u.id DESC LIMIT ? OFFSET ?
            """,
            tuple(params) + (size, offset),
        )
        return {
            "total": int(dict(total)["n"]) if total else 0,
            "page": int(page),
            "page_size": size,
            "records": [self._row(r) for r in rows],  # type: ignore[misc]
        }

    def get_record(self, record_id: int) -> dict[str, Any] | None:
        row = self.db.fetchone("SELECT * FROM usage_records WHERE id = ?", (int(record_id),))
        return self._row(row)
