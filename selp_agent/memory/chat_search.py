"""跨会话对话检索：给全局搜索框用。

和 ConversationHistory.search() 的区别：那个只在单个会话的已压缩区间里给模型找原文，
这里扫整库、跨项目，按会话聚合成给人看的结果列表。
本机十万级消息实测全表 LIKE 约 60ms（只搜人话）到 150ms（含工具结果），因此不建索引。
"""

from __future__ import annotations

import re
from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Any

# 单次最多参与排序的命中消息数，超出只看得分最高的这些并标记截断。
HIT_LIMIT = 300
# 每个会话最多展开几条命中，其余折叠成“还有 N 条”。
HITS_PER_SESSION = 3
# 一次最多返回多少个会话。
SESSION_LIMIT = 30
# 片段：首个命中词前留 60 字，总长 200 字，够两行展示又不至于把整段工具输出拖过来。
SNIPPET_HEAD = 60
SNIPPET_LEN = 200

# 只搜人话：用户输入、助手答复、补充、出错信息。
CHAT_KINDS = ("user", "assistant", "supplement", "error")
# 勾选“包含工具”时加上这两类；thinking 是过程草稿，永远不搜。
TOOL_KINDS = ("tool_call", "tool_result")
# 人话命中的得分倍率：工具结果通常 id 更新、篇幅更大，不压一下会把每个会话的首屏占满。
CHAT_SCORE_SQL = "CASE WHEN kind IN (" + ", ".join("'%s'" % kind for kind in CHAT_KINDS) + ") THEN 2 ELSE 1 END"

# 这些工具的输出是“读消息”本身（历史检索、全局搜索自己的回显），
# 里面必然把关键词再列一遍，带工具搜时会把真正的出处顶下去，直接排除。
ECHO_TOOLS = ("history_search", "read_conversation_turns", "read_call_records", "search_messages")


def _terms(query: str) -> list[str]:
    """按空格、逗号、分号切分，小写去重并保留输入顺序（越靠前权重越高）。"""
    terms = list(dict.fromkeys(
        term.lower() for term in re.split(r"[\s,，;；]+", query.strip()) if term
    ))
    if not terms:
        raise ValueError("请输入搜索关键词")
    if len(terms) > 5:
        raise ValueError("最多 5 个关键词，用空格分隔")
    return terms


def _flat_terms(query: str) -> list[str]:
    """子 Agent 用的口径：关键词可空（只按会话、时间、消息区间过滤），上限 8 个。"""
    terms = list(dict.fromkeys(
        term.lower() for term in re.split(r"[\s,，;；]+", str(query or "").strip()) if term
    ))
    if len(terms) > 8:
        raise ValueError("最多 8 个关键词，用空格分隔")
    return terms


def _day_bounds(since: str, until: str) -> tuple[float, float]:
    """把 YYYY-MM-DD（或带时间的格式）换算成本地时间戳；until 只给日期时包含当天。"""
    def start_of(value: str) -> float:
        text = str(value or "").strip()
        if not text:
            return 0.0
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError("时间应为 YYYY-MM-DD 或 YYYY-MM-DD HH:MM 格式") from exc
        if moment.tzinfo is not None:
            moment = moment.astimezone().replace(tzinfo=None)
        return moment.timestamp()

    since_ts = start_of(since)
    until_text = str(until or "").strip()
    until_ts = start_of(until)
    if until_ts and ":" not in until_text:
        until_ts = (datetime.fromtimestamp(until_ts) + timedelta(days=1)).timestamp()
    return since_ts, until_ts


def _tidy(text: str, head: bool, tail: bool) -> str:
    """压掉多余空白（工具输出里大量缩进和空行），再补省略号。"""
    body = " ".join(str(text or "").split())
    return ("…" if head else "") + body + ("…" if tail else "")


def _placeholders(count: int) -> str:
    return ",".join("?" for _ in range(count))


def _turn_of(turns: list[int], message_id: int) -> int:
    """二分找出 message_id 所属轮次的用户消息 id；还没有用户消息时返回 0。"""
    position = bisect_right(turns, message_id)
    return turns[position - 1] if position else 0


class ChatSearch:
    def __init__(self, store) -> None:
        self.store = store

    def search(self, *, query: str, scope: str = "all", project_id: str | None = None,
               include_tools: bool = False, session_limit: int = SESSION_LIMIT) -> dict[str, Any]:
        """scope=project 仍保留给接口兼容用；搜索界面固定搜全部项目。"""
        terms = _terms(query)
        project = project_id if scope == "project" and project_id else None
        kinds = CHAT_KINDS + (TOOL_KINDS if include_tools else ())
        hits = self._ranked_hits(terms, kinds, project)
        titled = self._title_hits(terms, project)

        sessions = self._group(hits)
        self._attach_turns(sessions)
        for row in titled:
            sid = str(row["id"])
            if sid in sessions:
                sessions[sid]["title_match"] = True
                continue
            # 只有标题命中的会话没有片段，也要列出来，否则搜会话名搜不到。
            sessions[sid] = {
                "session_id": sid, "title": str(row["title"] or ""), "project_id": str(row["project_id"] or ""),
                "last_at": float(row["updated_at"] or 0), "hit_count": 0, "title_match": True, "hits": [],
                "archived": False, "project_hidden": False,
            }
        # 标题命中的排最前（会话名对上基本就是要找的那条），其余保持得分顺序。
        ordered = sorted(sessions.values(), key=lambda item: not item["title_match"])

        self._fill_meta(ordered)
        return {
            "query": query.strip(),
            "terms": terms,
            "session_count": len(ordered),
            "hit_total": sum(item["hit_count"] for item in ordered),
            "sessions": ordered[:session_limit],
            "truncated": len(ordered) > session_limit,
            "include_tools": include_tools,
            "scope": "project" if project else "all",
        }

    def hits_in_session(self, *, query: str, session_id: str, include_tools: bool = False,
                        offset: int = HITS_PER_SESSION, limit: int = 20) -> dict[str, Any]:
        """展开某个会话里的更多命中：首屏每个会话只展开 3 条，剩下的点“还有 N 条”。"""
        terms = _terms(query)
        kinds = CHAT_KINDS + (TOOL_KINDS if include_tools else ())
        rows = self._ranked_hits(terms, kinds, None, session_id=session_id)
        start = max(offset, 0)
        page = rows[start:start + max(limit, 1)]
        turns = self._turn_ids(session_id)
        return {
            "session_id": session_id,
            "total": len(rows),
            "hits": [self._hit(row, _turn_of(turns, int(row["id"]))) for row in page],
            "next_offset": start + len(page) if start + len(page) < len(rows) else None,
        }

    def search_flat(self, *, query: str = "", session_id: str | None = None, project_id: str | None = None,
                    since: str = "", until: str = "", start_message_id: int = 0, end_message_id: int = 0,
                    include_tools: bool = False, offset: int = 0, limit: int = 10,
                    exclude_session_id: str = "") -> dict[str, Any]:
        """平铺返回命中消息，给记忆子 Agent 兜底检索用。

        和 search() 的区别：不按会话聚合；query 可以不传（只按会话 / 时间 / 消息区间过滤）；
        关键词上限 8 个。命中结果同时给出 turn_message_id，可直接接 read_conversation_turns。
        """
        terms = _flat_terms(query)
        size = max(1, min(int(limit), 10))
        start = max(int(offset), 0)
        kinds = CHAT_KINDS + (TOOL_KINDS if include_tools else ())
        text_expr = "CASE WHEN m.kind='tool_call' THEN COALESCE(m.tool_name,'') || ' ' || COALESCE(m.tool_args_json,'') ELSE COALESCE(m.content,'') END"
        where = [f"m.kind IN ({_placeholders(len(kinds))})"]
        params: list[Any] = list(kinds)
        if session_id:
            where.append("m.session_id = ?")
            params.append(session_id)
        elif project_id:
            where.append("m.session_id IN (SELECT id FROM sessions WHERE project_id = ?)")
            params.append(project_id)
        if exclude_session_id:
            where.append("m.session_id != ?")
            params.append(exclude_session_id)
        since_ts, until_ts = _day_bounds(since, until)
        if since_ts:
            where.append("m.created_at >= ?")
            params.append(since_ts)
        if until_ts:
            where.append("m.created_at <= ?")
            params.append(until_ts)
        if start_message_id:
            where.append("m.id >= ?")
            params.append(int(start_message_id))
        if end_message_id:
            where.append("m.id <= ?")
            params.append(int(end_message_id))
        if include_tools:
            where.append(f"COALESCE(m.tool_name, '') NOT IN ({_placeholders(len(ECHO_TOOLS))})")
            params.extend(ECHO_TOOLS)
        # 计数和分页必须使用同一组关键词条件，避免空页仍提示继续翻页。
        if terms:
            where.append("(" + " OR ".join(f"instr(lower({text_expr}), ?) > 0" for _ in terms) + ")")
            params.extend(terms)
        condition = " AND ".join(where)
        total = self.store.fetchone(
            f"SELECT COUNT(*) AS n FROM messages m WHERE {condition}", tuple(params),
        )["n"]
        base = f"m.id, m.session_id, m.role, m.kind, m.tool_name, m.created_at, {text_expr} AS content, s.title AS session_title"
        if terms:
            weights = [(term, len(terms) - index) for index, term in enumerate(terms)]
            score_expr = " + ".join(
                f"CASE WHEN instr(lower({text_expr}), ?) > 0 THEN {weight} * {CHAT_SCORE_SQL} ELSE 0 END"
                for _, weight in weights
            )
            singles = [f"NULLIF(instr(lower({text_expr}), ?), 0)" for _ in weights]
            pos_expr = singles[0] if len(singles) == 1 else "COALESCE(" + ", ".join(singles) + ")"
            rows = self.store.fetchall(
                f"""SELECT hit.id, hit.session_id, hit.role, hit.kind, hit.tool_name, hit.created_at,
                           hit.session_title, hit.score,
                           substr(hit.content, max(1, hit.pos - ?), ?) AS snippet,
                           hit.pos > ? AS has_head, length(hit.content) > hit.pos + ? - 1 AS has_tail
                    FROM (
                        SELECT {base}, ({score_expr}) AS score, ({pos_expr}) AS pos
                        FROM messages m LEFT JOIN sessions s ON s.id = m.session_id
                        WHERE {condition}
                    ) hit
                    WHERE hit.score > 0
                    ORDER BY hit.score DESC, hit.id DESC LIMIT ? OFFSET ?""",
                tuple([SNIPPET_HEAD, SNIPPET_LEN, SNIPPET_HEAD + 1, SNIPPET_LEN]
                      + [term for term, _ in weights] + [term for term, _ in weights]
                      + params + [size, start]),
            )
        else:
            rows = self.store.fetchall(
                f"""SELECT {base}, substr({text_expr}, 1, ?) AS snippet, 0 AS has_head,
                           length({text_expr}) > ? AS has_tail
                    FROM messages m LEFT JOIN sessions s ON s.id = m.session_id
                    WHERE {condition}
                    ORDER BY m.id DESC LIMIT ? OFFSET ?""",
                tuple([SNIPPET_LEN, SNIPPET_LEN] + params + [size, start]),
            )
        hits = [
            {"session_id": str(row["session_id"]), "session_title": str(row["session_title"] or ""),
             "message_id": int(row["id"]), "role": str(row["role"]), "kind": str(row["kind"]),
             "tool_name": row["tool_name"] or "", "created_at": float(row["created_at"] or 0),
             "snippet": _tidy(row["snippet"], bool(row["has_head"]), bool(row["has_tail"]))}
            for row in rows
        ]
        self._attach_flat_turns(hits)
        return {"total": total, "hits": hits, "include_tools": include_tools,
                "next_offset": start + len(hits) if hits and start + len(hits) < total else None}

    def _attach_flat_turns(self, hits: list[dict[str, Any]]) -> None:
        """一次查完所有命中会话的用户消息 id，给每条命中标上所属轮次。"""
        ids = list({hit["session_id"] for hit in hits})
        if not ids:
            return
        turn_rows = self.store.fetchall(
            f"""SELECT id, session_id FROM messages
                WHERE role = 'user' AND kind = 'user'
                  AND session_id IN ({_placeholders(len(ids))})
                ORDER BY id""",
            tuple(ids),
        )
        by_session: dict[str, list[int]] = {}
        for row in turn_rows:
            by_session.setdefault(str(row["session_id"]), []).append(int(row["id"]))
        for hit in hits:
            hit["turn_message_id"] = _turn_of(by_session.get(hit["session_id"], []), hit["message_id"])

    # ------------------------------------------------------------------
    # 取数
    # ------------------------------------------------------------------

    def _ranked_hits(self, terms: list[str], kinds: tuple[str, ...], project_id: str | None,
                     session_id: str | None = None, limit: int = HIT_LIMIT) -> list[Any]:
        """多关键词 OR 匹配，按输入顺序递减加权；权重高的排前面，同分取新的。"""
        include_tools = any(kind in TOOL_KINDS for kind in kinds)
        weights = [(term, len(terms) - index) for index, term in enumerate(terms)]
        # 人话命中加权：含工具搜时工具结果往往紧跟回答、id 更新，不加权会挤满每个会话的首屏。
        score_expr = " + ".join(
            f"CASE WHEN instr(lower(content), ?) > 0 THEN {weight} * {CHAT_SCORE_SQL} ELSE 0 END"
            for _, weight in weights
        )
        # 片段取权重最高那个词的命中位置：NULLIF 把未命中（0）变成 NULL，COALESCE 取首个非空。
        singles = ["NULLIF(instr(lower(content), ?), 0)" for _ in weights]
        pos_expr = singles[0] if len(singles) == 1 else "COALESCE(" + ", ".join(singles) + ")"
        scope_sql = ""
        scope_params: list[Any] = []
        if session_id:
            scope_sql = " AND session_id = ?"
            scope_params.append(session_id)
        elif project_id:
            # 先筛该项目的会话 id：让 kind 索引继续生效，不连表扫。
            scope_sql = " AND session_id IN (SELECT id FROM sessions WHERE project_id = ?)"
            scope_params.append(project_id)
        echo_sql = ""
        if include_tools:
            echo_sql = f" AND COALESCE(tool_name, '') NOT IN ({_placeholders(len(ECHO_TOOLS))})"
        sql = f"""
            SELECT id, session_id, role, kind, tool_name, created_at,
                   substr(content, max(1, pos - ?), ?) AS snippet,
                   pos > ? AS has_head,
                   length(content) > pos + ? - 1 AS has_tail
            FROM (
                SELECT * FROM (
                    SELECT id, session_id, role, kind, tool_name, created_at, content,
                           ({score_expr}) AS score, ({pos_expr}) AS pos
                    FROM (SELECT id,session_id,role,kind,tool_name,created_at,
                      CASE WHEN kind='tool_call' THEN COALESCE(tool_name,'') || ' ' || COALESCE(tool_args_json,'') ELSE COALESCE(content,'') END AS content
                      FROM messages)
                    WHERE kind IN ({_placeholders(len(kinds))}){scope_sql}{echo_sql}
                ) WHERE score > 0
                ORDER BY score DESC, id DESC
                LIMIT ?
            )
        """
        params: list[Any] = [SNIPPET_HEAD, SNIPPET_LEN, SNIPPET_HEAD + 1, SNIPPET_LEN]
        params.extend(term for term, _ in weights)
        params.extend(term for term, _ in weights)
        params.extend(kinds)
        params.extend(scope_params)
        if include_tools:
            params.extend(ECHO_TOOLS)
        params.append(limit)
        return self.store.fetchall(sql, tuple(params))

    def _title_hits(self, terms: list[str], project_id: str | None) -> list[Any]:
        """会话标题命中：搜“ES查询排除embedding”这类名字时，消息里可能一个字都没有。"""
        where = " AND ".join("lower(title) LIKE ?" for _ in terms)
        scope_sql = " AND project_id = ?" if project_id else ""
        params: list[Any] = [f"%{term}%" for term in terms]
        if project_id:
            params.append(project_id)
        return self.store.fetchall(
            f"""SELECT id, title, project_id, updated_at FROM sessions
                WHERE ({where}){scope_sql}
                ORDER BY updated_at DESC LIMIT 20""",
            tuple(params),
        )

    # ------------------------------------------------------------------
    # 组装
    # ------------------------------------------------------------------

    @staticmethod
    def _hit(row: Any, turn_id: int = 0) -> dict[str, Any]:
        return {
            # message_id 是命中的那条消息本身；turn_message_id 是它所属轮次的用户消息。
            # 工具结果的 message_id 对不上任何气泡，前端要用 turn_message_id 才能定位到轮次。
            "message_id": int(row["id"]),
            "turn_message_id": turn_id,
            "role": str(row["role"]),
            "kind": str(row["kind"]),
            "tool_name": row["tool_name"] or "",            "created_at": float(row["created_at"] or 0),
            "snippet": _tidy(row["snippet"], bool(row["has_head"]), bool(row["has_tail"])),
        }

    def _turn_ids(self, session_id: str) -> list[int]:
        rows = self.store.fetchall(
            """SELECT id FROM messages
               WHERE session_id = ? AND role = 'user' AND kind = 'user'
               ORDER BY id""",
            (session_id,),
        )
        return [int(row["id"]) for row in rows]

    def _attach_turns(self, sessions: dict[str, dict[str, Any]]) -> None:
        """给每条命中标上所属轮次（用户消息 id）。

        一次查完所有命中会话的用户消息 id，避免每个会话一次 N+1 查询。
        """
        ids = list(sessions)
        if not ids:
            return
        turn_rows = self.store.fetchall(
            f"""SELECT id, session_id FROM messages
                WHERE role = 'user' AND kind = 'user'
                  AND session_id IN ({_placeholders(len(ids))})
                ORDER BY id""",
            tuple(ids),
        )
        by_session: dict[str, list[int]] = {}
        for row in turn_rows:
            by_session.setdefault(str(row["session_id"]), []).append(int(row["id"]))
        for entry in sessions.values():
            turns = by_session.get(entry["session_id"], [])
            for hit in entry["hits"]:
                hit["turn_message_id"] = _turn_of(turns, hit["message_id"])

    @staticmethod
    def _group(rows: list[Any]) -> dict[str, dict[str, Any]]:
        sessions: dict[str, dict[str, Any]] = {}
        for row in rows:
            sid = str(row["session_id"])
            entry = sessions.get(sid)
            if entry is None:
                entry = {"session_id": sid, "title": "", "project_id": "", "last_at": 0.0,
                         "hit_count": 0, "title_match": False, "hits": [],
                         "archived": False, "project_hidden": False}
                sessions[sid] = entry
            entry["hit_count"] += 1
            entry["last_at"] = max(entry["last_at"], float(row["created_at"] or 0))
            if len(entry["hits"]) < HITS_PER_SESSION:
                entry["hits"].append(ChatSearch._hit(row))
        return sessions

    def _fill_meta(self, entries: list[dict[str, Any]]) -> None:
        """消息表里没有标题和项目名，按命中的会话 id 补一次。"""
        ids = [entry["session_id"] for entry in entries]
        if not ids:
            return
        # 搜索不排除隐藏项目和归档会话：这两类内容照样能翻出来，
        # archived 交给前端提示“已归档”，点开时先恢复；project_hidden 只用于展示。
        rows = self.store.fetchall(
            f"""SELECT s.id, s.title, s.project_id, s.archived_at,
                       p.name AS project_name, p.enabled AS project_enabled
                FROM sessions s LEFT JOIN projects p ON p.id = s.project_id
                WHERE s.id IN ({_placeholders(len(ids))})""",
            tuple(ids),
        )
        meta = {str(row["id"]): row for row in rows}
        for entry in entries:
            row = meta.get(entry["session_id"])
            if row is None:
                entry["title"] = entry["title"] or "（会话已删除）"
                entry["project_name"] = ""
                continue
            entry["title"] = entry["title"] or str(row["title"] or "新会话")
            entry["project_id"] = entry["project_id"] or str(row["project_id"] or "")
            entry["project_name"] = str(row["project_name"] or "")
            entry["archived"] = row["archived_at"] is not None
            entry["project_hidden"] = not row["project_enabled"]
