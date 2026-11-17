"""事件记忆：单表 + prev_id 指针链。

一条「事件」是某件事的某一步：这件事发生了什么、结论变成了什么。
整条链（沿 prev_id 往上、再沿子节点往下）就是这件事的前因后果。
关键词只负责召回，串联完全由指针决定。
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from .conversation import ConversationHistory


_ID_RE = re.compile(r"^[0-9a-f]{32}$")
# 链遍历的深度上限：改线出错成环时靠它兜底，不靠死循环。
MAX_DEPTH = 200
# 展平成列表时，最终一遍要靠它兜住批量查询的规模。
SEARCH_LIMIT = 10


def _terms(query: str) -> list[str]:
    terms = list(dict.fromkeys(term.lower() for term in re.split(r"[\s,，;；]+", query.strip()) if term))
    if len(terms) > 8:
        raise ValueError("最多 8 个关键词，用空格分隔")
    return terms


def _day_start(value: str) -> float:
    """把 YYYY-MM-DD 或完整日期时间换算成本地时间戳；空串返回 0。"""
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


def _day_end(value: str) -> float:
    """结束边界取当天的最后一刻：只给日期时包含整天的内容。"""
    text = str(value or "").strip()
    if not text:
        return 0.0
    start = _day_start(text)
    if text.count(":") >= 1:
        return start
    return (datetime.fromtimestamp(start) + timedelta(days=1)).timestamp()


class EventStore:
    def __init__(self, db) -> None:
        self.db = db
        self.history = ConversationHistory(db)

    @staticmethod
    def _check_id(event_id: str) -> None:
        if not _ID_RE.fullmatch(str(event_id or "")):
            raise ValueError("无效的事件 ID")

    @staticmethod
    def _row(row) -> dict[str, Any]:
        item = dict(row)
        item["keywords"] = json.loads(item.pop("keywords_json") or "[]")
        item["start_at"] = float(item.get("start_at") or 0)
        item["end_at"] = float(item.get("end_at") or 0)
        return item

    # ------------------------------------------------------------------
    # 单条读写
    # ------------------------------------------------------------------

    def get(self, event_id: str) -> dict[str, Any] | None:
        self._check_id(event_id)
        row = self.db.fetchone("SELECT * FROM event_steps WHERE id = ?", (event_id,))
        return self._row(row) if row else None

    def next_ids(self, event_id: str) -> list[str]:
        """直接下一步的 ID 列表；只给 ID，不展开内容。"""
        rows = self.db.fetchall(
            "SELECT id FROM event_steps WHERE prev_id = ? ORDER BY start_at, id", (event_id,),
        )
        return [str(row["id"]) for row in rows][:20]

    def append(self, data: dict[str, Any]) -> dict[str, Any]:
        """写入一步事件；prev_id 为空表示这是一条新链的起点。"""
        title = str(data.get("title") or "").strip()
        body = str(data.get("body") or "").strip()
        if not title or not body:
            raise ValueError("标题和正文不能为空")
        if len(title) > 50:
            raise ValueError("标题最多 50 字")
        if len(body) > 300:
            raise ValueError("正文最多 300 字")
        keywords = data.get("keywords") or []
        if not isinstance(keywords, list) or len(keywords) > 12:
            raise ValueError("关键词最多 12 个")
        prev_id = str(data.get("prev_id") or "").strip()
        if prev_id:
            self._check_id(prev_id)
            if self.get(prev_id) is None:
                raise ValueError("要接续的事件不存在，请从候选或检索结果里选，别自己编 ID")
        event_id = uuid.uuid4().hex
        now = time.time()
        self.db.execute(
            """INSERT INTO event_steps
               (id, prev_id, title, body, keywords_json, project_id, session_id,
                start_message_id, end_message_id, start_at, end_at, use_count, last_used_at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)""",
            (event_id, prev_id, title, body,
             json.dumps([str(item).strip() for item in keywords if str(item).strip()], ensure_ascii=False),
             str(data.get("project_id") or ""), str(data.get("session_id") or ""),
             int(data.get("start_message_id") or 0), int(data.get("end_message_id") or 0),
             float(data.get("start_at") or 0), float(data.get("end_at") or 0), now, now),
        )
        return self.get(event_id)

    def update(self, event_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """修正标题、正文或关键词；结构改动走 reconnect。"""
        current = self.get(event_id)
        if current is None:
            raise ValueError("事件不存在")
        title = str(data.get("title") or current["title"]).strip()
        body = str(data.get("body") or current["body"]).strip()
        if not title or not body:
            raise ValueError("标题和正文不能为空")
        if len(title) > 50 or len(body) > 300:
            raise ValueError("标题最多 50 字、正文最多 300 字")
        keywords = data.get("keywords")
        if keywords is None:
            keywords = current["keywords"]
        if not isinstance(keywords, list) or len(keywords) > 12:
            raise ValueError("关键词最多 12 个")
        self.db.execute(
            "UPDATE event_steps SET title = ?, body = ?, keywords_json = ?, updated_at = ? WHERE id = ?",
            (title, body, json.dumps([str(item).strip() for item in keywords if str(item).strip()],
                                     ensure_ascii=False), time.time(), event_id),
        )
        return self.get(event_id)

    def reconnect(self, event_id: str, prev_id: str) -> dict[str, Any]:
        """改接指针：合并、拆分、接错线都只需要改这一条。"""
        self._check_id(event_id)
        current = self.get(event_id)
        if current is None:
            raise ValueError("事件不存在")
        prev_id = str(prev_id or "").strip()
        if prev_id:
            self._check_id(prev_id)
            if prev_id == event_id:
                raise ValueError("不能把自己接在自己后面")
            if self.get(prev_id) is None:
                raise ValueError("要接续的事件不存在")
            if prev_id in self.descendant_ids(event_id):
                raise ValueError("这个 ID 在自己这条链的下游，接上去会成环")
        self.db.execute(
            "UPDATE event_steps SET prev_id = ?, updated_at = ? WHERE id = ?",
            (prev_id, time.time(), event_id),
        )
        saved = self.get(event_id)
        return {"status": "saved", **{key: saved[key] for key in ("id", "prev_id", "title")}}

    def delete(self, event_id: str) -> bool:
        """删除一条；它的子节点改接到它的上一步，链不断。"""
        self._check_id(event_id)
        current = self.get(event_id)
        if current is None:
            return False
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute("UPDATE event_steps SET prev_id = ?, updated_at = ? WHERE prev_id = ?",
                         (current["prev_id"], now, event_id))
            conn.execute("DELETE FROM event_steps WHERE id = ?", (event_id,))
        return True

    def detach_session(self, session_id: str) -> None:
        """会话被删：内容保留，来源标成空，不删事件。"""
        self.db.execute(
            "UPDATE event_steps SET session_id = '', updated_at = ? WHERE session_id = ?",
            (time.time(), session_id),
        )

    def record_use(self, event_ids: list[str]) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            conn.executemany(
                "UPDATE event_steps SET use_count = use_count + 1, last_used_at = ? WHERE id = ?",
                [(now, item) for item in dict.fromkeys(event_ids)],
            )

    def existing_ids(self, event_ids: list[str]) -> list[str]:
        """按传入顺序返回真实存在的事件 ID，过滤引用标记里的无效值。"""
        ordered = list(dict.fromkeys(
            str(item).strip().lower() for item in event_ids if str(item).strip()
        ))
        ordered = [item for item in ordered if _ID_RE.fullmatch(item)]
        if not ordered:
            return []
        placeholders = ",".join("?" for _ in ordered)
        rows = self.db.fetchall(
            f"SELECT id FROM event_steps WHERE id IN ({placeholders})", tuple(ordered),
        )
        found = {row["id"] for row in rows}
        return [item for item in ordered if item in found]

    # ------------------------------------------------------------------
    # 检索
    # ------------------------------------------------------------------

    def page(self, query: str = "", offset: int = 0, limit: int | None = 100,
             project_id: str = "", since: str = "", until: str = "") -> dict[str, Any]:
        """设置页用的分页列表：不限 10 条，返回与 search 同构的条目。"""
        return self.search(query, limit=limit or 100, project_id=project_id, since=since, until=until,
                           offset=offset, page=True)

    def search(self, query: str = "", limit: int = 5, project_id: str = "",
               since: str = "", until: str = "", session_id: str = "",
               offset: int = 0, page: bool = False) -> dict[str, Any]:
        """关键词 + 时间区间 + 项目过滤；时间按 [start_at, end_at] 与区间重叠判断。"""
        terms = _terms(query)
        conditions: list[str] = []
        scope_params: list[Any] = []
        weights: list[str] = []
        hits: list[str] = []
        # 每个关键词在 title / keywords / body 三个字段上各一个占位符，权重 4 / 2 / 0.5。
        keyword_params: list[Any] = []
        for term in terms:
            clauses = [f"instr(lower({field}), lower(?)) > 0" for field in ("title", "keywords_json", "body")]
            hits.append("(" + " OR ".join(clauses) + ")")
            keyword_params.extend([term, term, term])
            weights.extend(f"CASE WHEN {clause} THEN {weight} ELSE 0 END"
                           for weight, clause in zip((4, 2, 0.5), clauses))
        score = " + ".join(weights) if weights else "0"
        match_count = " + ".join(f"CASE WHEN {hit} THEN 1 ELSE 0 END" for hit in hits) if hits else "0"
        if terms:
            conditions.append("(" + " OR ".join(hits) + ")")
        since_ts, until_ts = _day_start(since), _day_end(until)
        if since_ts:
            conditions.append("end_at >= ?")
            scope_params.append(since_ts)
        if until_ts:
            conditions.append("start_at <= ?")
            scope_params.append(until_ts)
        if project_id:
            conditions.append("project_id = ?")
            scope_params.append(project_id)
        if session_id:
            conditions.append("session_id = ?")
            scope_params.append(session_id)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        # 没有关键词时不要输出 `ORDER BY (0) DESC`：SQLite 会把括号里的整数当列序号。
        # 有关键词时：命中词数 → 字段权重 → 被引用次数。use_count 只在同分时起作用，
        # 不会把被多次引用但与本次查询无关的旧事件顶上来。无关键词的列表不参考它，否则靠引用
        # 堆高的几条会长期占住设置页首屏。
        order_parts = ([f"({match_count}) DESC", f"({score}) DESC", "use_count DESC"] if terms
                       else []) + ["start_at DESC", "id DESC"]
        total = self.db.fetchone("SELECT COUNT(*) AS n FROM event_steps" + where,
                                 tuple(keyword_params + scope_params))["n"]
        size = min(max(int(limit), 1), 200) if page else min(max(int(limit), 1), SEARCH_LIMIT)
        # 参数顺序：WHERE 的关键词 → WHERE 的过滤条件 → ORDER BY 的命中词数 → ORDER BY 的权重 → LIMIT/OFFSET。
        sql = (f"SELECT * FROM event_steps{where} "
               f"ORDER BY {', '.join(order_parts)} LIMIT ? OFFSET ?")
        rows = self.db.fetchall(sql, tuple(keyword_params + scope_params + keyword_params + keyword_params
                                           + [size, max(int(offset), 0)]))
        items = []
        for row in rows:
            item = self._row(row)
            item.update(self._item(item, terms))
            items.append(item)
        return {"items": items, "total": total,
                "status": "matched" if items else ("no_keyword_match" if terms else "no_event")}

    def recently(self, session_id: str, limit: int = 5, before_message_id: int = 0) -> list[dict[str, Any]]:
        """本会话最近产出的事件，作为「接着哪一步」的候选。

        before_message_id > 0 时只要「结束消息 id ≤ 该值」的事件：分支会话用它去
        原会话取分支点之前的步骤，不能把分支点之后（另一条支线）的事带过来。
        end_message_id = 0 是手动整理写下的事件，没有区间，不受这条限制。
        """
        condition = "session_id = ?"
        params: list[Any] = [session_id]
        if int(before_message_id) > 0:
            condition += " AND (end_message_id = 0 OR end_message_id <= ?)"
            params.append(int(before_message_id))
        rows = self.db.fetchall(
            f"""SELECT id, title, start_at, end_at, session_id FROM event_steps
               WHERE {condition} ORDER BY start_at DESC, id DESC LIMIT ?""",
            (*params, min(max(int(limit), 1), 20)),
        )
        return [{"id": row["id"], "title": row["title"],
                 "at": ConversationHistory._timestamp(row["start_at"]),
                 "session_id": row["session_id"]} for row in rows]

    def fork_chain(self, session_id: str) -> list[dict[str, Any]]:
        """沿分支链向上找祖先会话及其分支点（分支可能嵌套多层）。

        分支会话的记录都记在原会话 id 上；只看本会话会把它们全漏掉，模型接不上就
        另起一条链。返回值是「直接父会话 → 更早的祖先」，每项带 before_message_id
        作为截止位置。
        """
        chain: list[dict[str, Any]] = []
        current, seen = session_id, {session_id}
        while True:
            row = self.db.fetchone(
                "SELECT value FROM memory_job_state WHERE key = ?", (f"fork_from:{current}",)
            )
            if not row:
                return chain
            try:
                data = json.loads(row["value"])
                parent = str(data.get("session_id") or "")
                cut = int(data.get("message_id") or 0)
            except (TypeError, ValueError):
                return chain
            if not parent or parent in seen:
                return chain
            seen.add(parent)
            chain.append({"session_id": parent, "before_message_id": cut})
            current = parent

    def _item(self, item: dict[str, Any], terms: list[str]) -> dict[str, Any]:
        """一条检索结果：截片段 + 标出它在链上的位置。"""
        lowered = item["body"].lower()
        positions = [lowered.find(term) for term in terms]
        start = max(0, min((pos for pos in positions if pos >= 0), default=0) - 60)
        return {
            "snippet": item["body"][start:start + 240],
            "matched_keywords": [term for term in terms if any(
                term in str(item[field]).lower() for field in ("title", "keywords", "body"))],
            "at": ConversationHistory._timestamp(item["start_at"]),
            "thread": self.thread_index(item),
        }

    # ------------------------------------------------------------------
    # 链
    # ------------------------------------------------------------------

    def descendant_ids(self, event_id: str) -> set[str]:
        rows = self.db.fetchall(
            """WITH RECURSIVE sub(id, depth) AS (
                   SELECT id, 1 FROM event_steps WHERE prev_id = ?
                   UNION
                   SELECT p.id, sub.depth + 1 FROM event_steps p
                   JOIN sub ON p.prev_id = sub.id WHERE sub.depth < ?
               )
               SELECT id FROM sub""",
            (event_id, MAX_DEPTH),
        )
        return {str(row["id"]) for row in rows}

    def ancestor_ids(self, event_id: str) -> list[str]:
        """从本条往上直到链起点，返回值是「最近 → 最远」。"""
        chain: list[str] = []
        current = self.get(event_id)
        seen = {event_id}
        while current and current["prev_id"] and len(chain) < MAX_DEPTH:
            parent_id = str(current["prev_id"])
            if parent_id in seen:
                break
            seen.add(parent_id)
            chain.append(parent_id)
            current = self.get(parent_id)
        return chain

    def chain(self, event_id: str) -> dict[str, Any]:
        """整条链：根 → 叶，指针顺序排列（并列子节点按时间）；每条只给日期、标题和 ID。"""
        current = self.get(event_id)
        if current is None:
            raise ValueError("事件不存在")
        ids = set(self.ancestor_ids(event_id)) | {event_id} | self.descendant_ids(event_id)
        nodes = self._nodes(ids)
        return {"nodes": nodes, "current": current}

    def thread(self, event_id: str, limit: int = 40) -> dict[str, Any]:
        data = self.chain(event_id)
        nodes = data["nodes"]
        current = data["current"]
        total = len(nodes)
        position = next((index + 1 for index, node in enumerate(nodes) if node["id"] == event_id), 0)
        size = max(int(limit), 1)
        truncated = total > size
        if truncated:
            half = size // 2
            start = max(0, min(position - 1 - half, total - size))
            nodes = nodes[start:start + size]
        return {
            "root_title": nodes[0]["title"] if nodes else current["title"],
            "position": position, "total": total,
            "thread": [{**node, "current": node["id"] == event_id} for node in nodes],
            "thread_truncated": truncated,
        }

    def thread_index(self, node_source: dict[str, Any]) -> dict[str, Any]:
        """只要链位置（给检索结果用）：向上数出这是第几步，向下数出整条链多长。"""
        ancestors = self.ancestor_ids(node_source["id"])
        position = len(ancestors) + 1
        title = node_source["title"]
        if ancestors:
            root = self.get(ancestors[-1])
            title = root["title"] if root else title
        total = position + len(self.descendant_ids(node_source["id"]))
        return {"root_title": title, "position": position, "total": total}

    def _nodes(self, ids: set[str]) -> list[dict[str, Any]]:
        """按指针顺序把一组节点排成链：先找链起点，再逐层往子节点走。

        同一层的并列子节点按时间、ID 排序；这样即使数据库里时间戳相同，
        链的顺序也稳定，position 不会随机措。
        """
        if not ids:
            return []
        wanted = list(ids)
        rows: dict[str, dict[str, Any]] = {}
        for index in range(0, len(wanted), 200):
            chunk = wanted[index:index + 200]
            placeholders = ",".join("?" for _ in chunk)
            for row in self.db.fetchall(
                f"""SELECT id, prev_id, title, start_at, end_at, session_id
                    FROM event_steps WHERE id IN ({placeholders})""",
                tuple(chunk),
            ):
                rows[row["id"]] = {
                    "id": row["id"], "prev_id": row["prev_id"], "title": row["title"],
                    "start_at": float(row["start_at"] or 0),
                    "at": ConversationHistory._timestamp(row["start_at"]),
                    "end_at": ConversationHistory._timestamp(row["end_at"]),
                    "session_id": row["session_id"],
                    "_sort": (float(row["start_at"] or 0), row["id"]),
                }
        children: dict[str, list[str]] = {}
        for node in rows.values():
            children.setdefault(node["prev_id"], []).append(node["id"])
        for items in children.values():
            items.sort(key=lambda item: rows[item]["_sort"])
        # 起点：prev_id 不在本次集合里的节点（自己就是链头）。
        roots = sorted((node["id"] for node in rows.values() if node["prev_id"] not in rows),
                       key=lambda item: rows[item]["_sort"])
        ordered: list[dict[str, Any]] = []
        visited: set[str] = set()
        for root in roots:
            stack = [root]
            while stack:
                node_id = stack.pop()
                if node_id in visited or node_id not in rows:
                    continue
                visited.add(node_id)
                node = dict(rows[node_id])
                node.pop("_sort", None)
                ordered.append(node)
                stack.extend(reversed(children.get(node_id, [])))
        return ordered

    # ------------------------------------------------------------------
    # 给维护任务用
    # ------------------------------------------------------------------

    def roots(self) -> list[dict[str, Any]]:
        """每条链的起点。维护只看起点，扫的量是链的条数而不是事件总数。"""
        rows = self.db.fetchall(
            """SELECT id, title, start_at FROM event_steps
               WHERE prev_id = '' ORDER BY start_at DESC"""
        )
        return [{"id": row["id"], "title": row["title"],
                 "at": ConversationHistory._timestamp(row["start_at"])} for row in rows]

    def root_ids_since(self, after: float) -> tuple[list[str], float]:
        """增量体检：返回 created_at 晚于水位的全部新事件所在链的起点，以及区间上界。

        一次扫完整个区间、不中途截断：链的身份由起点决定，一条链的后续事件可能晚于
        起点很久。若按条数截断，水位停在中途，下一批读到同链的后续事件会重新认出
        同一个起点，造成跨批重复体检。整段扫完再交给调用方分次处理，才能不漏不重。

        按 created_at 而非 updated_at：改接、删除是整理自己的写操作，不该触发再次
        体检；新增事件才需要复查它所在的整条链。新事件接到老链上时沿 prev_id 找到
        起点，起点本身被删等异常情况按事件自身 ID 兜底，避免漏检。
        """
        rows = self.db.fetchall(
            "SELECT id, prev_id, created_at FROM event_steps WHERE created_at > ? ORDER BY created_at, id",
            (after,),
        )
        if not rows:
            return [], after
        roots: list[str] = []
        seen: set[str] = set()
        for row in rows:
            root_id = str(row["id"])
            current = str(row["prev_id"] or "")
            visited = {root_id}
            while current and current not in visited:
                visited.add(current)
                parent = self.get(current)
                if parent is None or not parent.get("prev_id"):
                    root_id = current
                    break
                current = str(parent["prev_id"])
            if root_id not in seen:
                seen.add(root_id)
                roots.append(root_id)
        # 区间上界取最后一条事件的 created_at：整段链根都处理完后才允许把水位推到这里。
        return roots, float(rows[-1]["created_at"])
