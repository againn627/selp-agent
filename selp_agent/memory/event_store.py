"""SQLite event memories, keyword retrieval, usage tracking and retention."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime
from typing import Any

import yaml

from ..text_edit import apply_text_edits


_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_CATALOG_FIELDS = (
    "id", "title", "summary", "keywords", "occurred_at", "source_project_id",
    "use_count", "last_used_at", "created_at", "updated_at",
)


class EventStore:
    def __init__(self, db, *, migrate: bool = True) -> None:
        self.db = db
        if migrate:
            self.migrate_legacy()

    @staticmethod
    def _check_id(event_id: str) -> None:
        if not _ID_RE.fullmatch(event_id):
            raise ValueError("无效的事件记忆 ID")

    @staticmethod
    def _event(row) -> dict[str, Any]:
        event = dict(row)
        event["keywords"] = json.loads(event.pop("keywords_json"))
        event["sources"] = json.loads(event.pop("sources_json"))
        event.pop("retention_anchor_at", None)
        event.pop("legacy_hash", None)
        return event

    @staticmethod
    def _catalog_item(event: dict[str, Any]) -> dict[str, Any]:
        return {key: event.get(key) for key in _CATALOG_FIELDS}

    def migrate_legacy(self, *, cleanup: bool = True) -> int:
        """Commit and verify documents before deleting sources; safe to retry."""
        root = (self.db.data_dir / "memory" / "events").resolve()
        if not root.is_dir():
            return 0
        documents = []
        allowed = set(_CATALOG_FIELDS) | {"body", "sources"}
        for path in sorted(root.glob("*.md")):
            if path.is_symlink() or path.resolve().parent != root:
                raise ValueError(f"事件迁移路径无效: {path.name}")
            raw = path.read_bytes()
            text = raw.decode("utf-8").replace("\r\n", "\n")
            if not text.startswith("---\n"):
                raise ValueError(f"事件记忆缺少元数据: {path.name}")
            metadata, separator, body = text[4:].partition("\n---\n")
            event = yaml.safe_load(metadata)
            if not separator or not isinstance(event, dict) or event.get("id") != path.stem:
                raise ValueError(f"事件记忆格式错误: {path.name}")
            self._check_id(event["id"])
            event.update(body=body.strip(), occurred_at=str(event.get("occurred_at") or ""))
            if event.keys() - allowed:
                raise ValueError(f"事件包含未知字段，保留原文件: {path.name}")
            event.setdefault("last_used_at", None)
            documents.append((path, event, hashlib.sha256(raw).hexdigest()))
        now = time.time()
        with self.db.transaction() as conn:
            for path, event, fingerprint in documents:
                row = conn.execute("SELECT * FROM event_memories WHERE id = ?", (event["id"],)).fetchone()
                if row:
                    if row["legacy_hash"] != fingerprint:
                        raise ValueError(f"事件迁移冲突，保留原文件: {path.name}")
                    continue
                if conn.execute("SELECT 1 FROM event_memory_deletions WHERE id = ?", (event["id"],)).fetchone():
                    raise ValueError(f"旧文件对应已删除的事件，保留原文件: {path.name}")
                conn.execute(
                    """INSERT INTO event_memories
                       (id, title, summary, keywords_json, body, occurred_at, source_project_id, sources_json,
                        created_at, updated_at, use_count, last_used_at, retention_anchor_at, legacy_hash)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (event["id"], event["title"], event["summary"], json.dumps(event["keywords"], ensure_ascii=False),
                     event["body"], event["occurred_at"], event["source_project_id"], json.dumps(event["sources"], ensure_ascii=False),
                     event["created_at"], event["updated_at"], event["use_count"], event["last_used_at"], now, fingerprint),
                )
                saved = self._event(conn.execute("SELECT * FROM event_memories WHERE id = ?", (event["id"],)).fetchone())
                if saved != event:
                    raise ValueError(f"事件迁移校验失败，保留原文件: {path.name}")
        if cleanup:
            for path, event, fingerprint in documents:
                if hashlib.sha256(path.read_bytes()).hexdigest() != fingerprint:
                    raise ValueError(f"迁移期间原文件发生变化，保留原文件: {path.name}")
                row = self.db.fetchone("SELECT legacy_hash FROM event_memories WHERE id = ?", (event["id"],))
                if not row or row["legacy_hash"] != fingerprint:
                    raise ValueError(f"事件迁移校验失败，保留原文件: {path.name}")
            for path, _, _ in documents:
                path.unlink()
            if not list(root.glob("*.md")):
                (root / "index.json").unlink(missing_ok=True)
                if not any(root.iterdir()):
                    root.rmdir()
        return len(documents)

    def get(self, event_id: str) -> dict[str, Any] | None:
        self._check_id(event_id)
        row = self.db.fetchone("SELECT * FROM event_memories WHERE id = ?", (event_id,))
        return self._event(row) if row else None

    def catalog(self) -> list[dict[str, Any]]:
        return self.page(limit=None)["events"]

    @staticmethod
    def keywords(query: str) -> list[str]:
        terms = list(dict.fromkeys(term.lower() for term in re.split(r"[\s,，;；]+", query.strip()) if term))
        if not terms or len(terms) > 5:
            raise ValueError("请输入 1–5 个关键词，用空格分隔")
        return terms

    def page(self, query: str = "", offset: int = 0, limit: int | None = 100) -> dict[str, Any]:
        terms = self.keywords(query) if query.strip() else []
        params: list[Any] = []
        conditions = []
        weights, hits = [], []
        for term in terms:
            clauses = [f"instr(lower({field}), lower(?)) > 0" for field in ("title", "keywords_json", "summary", "body")]
            hits.append("(" + " OR ".join(clauses) + ")")
            weights.extend(f"CASE WHEN {clause} THEN {weight} ELSE 0 END"
                           for weight, clause in zip((4, 2, 1, 0.5), clauses))
        if terms:
            conditions.append("(" + " OR ".join(hits) + ")")
            params.extend(term for term in terms for _ in range(4))
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        total = self.db.fetchone("SELECT COUNT(*) AS n FROM event_memories" + where, tuple(params))["n"]
        score = " + ".join(weights) if weights else "0"
        match_count = " + ".join(f"CASE WHEN {hit} THEN 1 ELSE 0 END" for hit in hits) if hits else "0"
        rank_params = [term for term in terms for _ in range(4)]
        columns = "*" if terms else "id, title, summary, keywords_json, occurred_at, source_project_id, use_count, last_used_at, created_at, updated_at, '[]' AS sources_json"
        sql = f"SELECT {columns}, ({match_count}) AS match_count, ({score}) AS score FROM event_memories{where} ORDER BY match_count DESC, score DESC, occurred_at DESC, id DESC"
        selected_params = rank_params + rank_params + params
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            selected_params.extend((max(1, limit), max(0, offset)))
        items = []
        for row in self.db.fetchall(sql, tuple(selected_params)):
            event = self._event(row)
            item = self._catalog_item(event)
            if terms:
                positions = [event["body"].lower().find(term) for term in terms]
                start = max(0, min((pos for pos in positions if pos >= 0), default=0) - 60)
                item["snippet"] = event["body"][start:start + 240]
                item["matched_keywords"] = [
                    term for term in terms
                    if any(term in str(event[field]).lower() for field in ("title", "summary", "keywords", "body"))
                ]
            items.append(item)
        return {"events": items, "total": total}

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        self.keywords(query)
        return self.page(query, limit=min(max(limit, 1), 10))["events"]

    def save(self, data: dict[str, Any], expected_updated_at: float | None = None,
             *, edits: list[dict[str, str]] | None = None,
             merge_event_ids: list[str] | None = None) -> dict[str, Any]:
        event_id = str(data.get("id") or uuid.uuid4().hex)
        self._check_id(event_id)
        with self.db.transaction() as conn:
            previous = self.get(event_id)
            if expected_updated_at is not None and (previous is None or previous["updated_at"] != expected_updated_at):
                raise ValueError("事件记忆已被其他操作修改，请重新读取")
            if edits is not None and "body" in data:
                raise ValueError("body 和 edits 不能同时提供")
            data = {**(previous or {}), **data}
            if edits is not None:
                if previous is None:
                    raise ValueError("新建事件必须提供完整 body，不能使用 edits")
                data["body"] = apply_text_edits(previous["body"], edits)
            sources = data.get("sources") or []
            if not isinstance(sources, list):
                raise ValueError("来源必须是列表")
            refs = list(sources)
            for merged_id in dict.fromkeys(merge_event_ids or []):
                if merged_id == event_id:
                    raise ValueError("不能将事件自身作为合并来源")
                merged = self.get(merged_id)
                if merged is None:
                    raise ValueError(f"合并来源事件不存在: {merged_id}")
                for ref in merged.get("sources") or []:
                    if ref not in refs:
                        refs.append(ref)
            title, summary, body = (str(data.get(key) or "").strip() for key in ("title", "summary", "body"))
            keywords = data.get("keywords") or []
            if not title or not summary or not body:
                raise ValueError("标题、摘要和行动指引不能为空")
            if len(title) > 100 or len(summary) > 300 or len(body) > 6000:
                raise ValueError("事件记忆内容过长")
            if not isinstance(keywords, list) or len(keywords) > 12:
                raise ValueError("关键词最多 12 个")
            occurred_at = str(data.get("occurred_at") or "").strip()
            if not occurred_at:
                raise ValueError("事件记忆必须填写事件时间")
            try:
                datetime.fromisoformat(occurred_at)
            except ValueError as exc:
                raise ValueError("事件时间应为 ISO 日期或日期时间") from exc
            now = max(time.time(), (previous or {}).get("updated_at", 0) + 0.000001)
            conn.execute(
                """INSERT INTO event_memories
                   (id, title, summary, keywords_json, body, occurred_at, source_project_id, sources_json,
                    created_at, updated_at, retention_anchor_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET title=excluded.title, summary=excluded.summary,
                       keywords_json=excluded.keywords_json, body=excluded.body, occurred_at=excluded.occurred_at,
                       source_project_id=excluded.source_project_id, sources_json=excluded.sources_json,
                       updated_at=excluded.updated_at""",
                (event_id, title, summary, json.dumps([str(k).strip() for k in keywords if str(k).strip()], ensure_ascii=False),
                 body, occurred_at, str(data.get("source_project_id") or ""), json.dumps(refs, ensure_ascii=False),
                 (previous or {}).get("created_at", now), now, now),
            )
            return self.get(event_id)

    @staticmethod
    def _delete(conn, event, reason: str, now: float) -> None:
        conn.execute("INSERT OR REPLACE INTO event_memory_deletions VALUES (?, ?, ?, ?)",
                     (event["id"], event["title"], reason, now))
        conn.execute("DELETE FROM event_memories WHERE id = ?", (event["id"],))

    def delete(self, event_id: str, expected_updated_at: float | None = None) -> bool:
        with self.db.transaction() as conn:
            event = self.get(event_id)
            if event is None:
                return False
            if expected_updated_at is not None and event["updated_at"] != expected_updated_at:
                raise ValueError("事件记忆已被其他操作修改，请重新读取")
            self._delete(conn, event, "manual", time.time())
            return True

    def remove_session_sources(self, session_id: str) -> None:
        with self.db.transaction() as conn:
            for row in conn.execute("SELECT id, sources_json FROM event_memories").fetchall():
                refs = json.loads(row["sources_json"])
                remaining = [ref for ref in refs if ref.get("session_id") != session_id]
                if remaining != refs:
                    conn.execute("UPDATE event_memories SET sources_json = ?, updated_at = ? WHERE id = ?",
                                 (json.dumps(remaining, ensure_ascii=False), time.time(), row["id"]))

    def record_use(self, event_ids: list[str]) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            conn.executemany("UPDATE event_memories SET use_count = use_count + 1, last_used_at = ? WHERE id = ?",
                             [(now, event_id) for event_id in dict.fromkeys(event_ids)])

    def existing_ids(self, event_ids: list[str]) -> list[str]:
        """按传入顺序返回真实存在于库中的事件 ID，用于过滤引用标记里的无效值。"""
        ordered = list(dict.fromkeys(
            str(item).strip().lower() for item in event_ids if str(item).strip()
        ))
        ordered = [item for item in ordered if _ID_RE.fullmatch(item)]
        if not ordered:
            return []
        placeholders = ",".join("?" for _ in ordered)
        rows = self.db.fetchall(f"SELECT id FROM event_memories WHERE id IN ({placeholders})", tuple(ordered))
        found = {row["id"] for row in rows}
        return [item for item in ordered if item in found]

    @staticmethod
    def _is_knowledge(sources: list[Any]) -> bool:
        """长期记忆迁移来的事件没有会话来源，按更长的老化窗口保留。"""
        return any(isinstance(ref, dict) and ref.get("kind") == "memory" for ref in sources)

    def prune(self, *, threshold: int = 100, unused_days: int = 90,
              knowledge_unused_days: int = 365) -> int:
        """Drop aged events; threshold only gates the check, never forces a quota.

        Session events expire after `unused_days`, migrated knowledge after
        `knowledge_unused_days`. Recent events are never removed to reach `threshold`.
        """
        now = time.time()
        cutoff = now - unused_days * 86400
        knowledge_cutoff = now - knowledge_unused_days * 86400
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM event_memory_deletions WHERE deleted_at < ?", (knowledge_cutoff,))
            rows = conn.execute(
                """SELECT id, title, sources_json, use_count, created_at, last_used_at, retention_anchor_at
                   FROM event_memories"""
            ).fetchall()
            if len(rows) <= threshold:
                return 0
            entries = []
            for row in rows:
                entries.append({
                    "id": row["id"], "title": row["title"], "use_count": row["use_count"],
                    "created_at": row["created_at"],
                    "anchor": row["last_used_at"] or row["retention_anchor_at"] or row["created_at"],
                    "knowledge": self._is_knowledge(json.loads(row["sources_json"])),
                })
            space = len(entries) - threshold
            chosen: dict[str, tuple[str, str]] = {}
            for entry in sorted(entries, key=lambda item: (item["use_count"], item["anchor"], item["id"])):
                if len(chosen) >= space:
                    break
                limit = knowledge_cutoff if entry["knowledge"] else cutoff
                if entry["anchor"] < limit and entry["created_at"] < limit:
                    chosen[entry["id"]] = (
                        "unused_knowledge" if entry["knowledge"] else "unused_90_days", entry["title"],
                    )
            for event_id, (reason, title) in chosen.items():
                self._delete(conn, {"id": event_id, "title": title}, reason, now)
            return len(chosen)
