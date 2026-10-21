"""File backed, searchable event memories.

Each Markdown document is authoritative.  index.json is only a rebuildable catalog.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from ..config import USER_DATA_DIR
from ..text_edit import apply_text_edits
from .file_memory import MemoryFileStore


EVENT_DIR = USER_DATA_DIR / "memory" / "events"
INDEX_PATH = EVENT_DIR / "index.json"
_WORD_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]+", re.IGNORECASE)
_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _terms(text: str) -> set[str]:
    terms: set[str] = set()
    for word in _WORD_RE.findall(text.lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
            if len(word) == 1:
                terms.add(word)
        else:
            terms.add(word)
    return terms


class EventStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._index_signature: tuple[tuple[str, int, int], ...] = ()
        EVENT_DIR.mkdir(parents=True, exist_ok=True)
        self.rebuild_index()

    @staticmethod
    def _signature() -> tuple[tuple[str, int, int], ...]:
        return tuple(sorted((path.name, path.stat().st_mtime_ns, path.stat().st_size)
                            for path in EVENT_DIR.glob("*.md")))

    @staticmethod
    def _path(event_id: str) -> Path:
        if not _ID_RE.fullmatch(event_id):
            raise ValueError("无效的事件记忆 ID")
        return EVENT_DIR / f"{event_id}.md"

    @staticmethod
    def _decode(path: Path) -> dict[str, Any]:
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            raise ValueError(f"事件记忆缺少元数据: {path}")
        metadata, separator, body = text[4:].partition("\n---\n")
        if not separator:
            raise ValueError(f"事件记忆格式错误: {path}")
        data = yaml.safe_load(metadata)
        if not isinstance(data, dict) or data.get("id") != path.stem:
            raise ValueError(f"事件记忆 ID 不匹配: {path}")
        data["body"] = body.strip()
        data["occurred_at"] = str(data.get("occurred_at") or "")
        return data

    @staticmethod
    def _catalog_item(event: dict[str, Any]) -> dict[str, Any]:
        return {key: event.get(key) for key in (
            "id", "title", "summary", "keywords", "occurred_at", "source_project_id",
            "use_count", "created_at", "updated_at",
        )}

    def rebuild_index(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._catalog_item(self._decode(path)) for path in EVENT_DIR.glob("*.md")]
            items.sort(key=lambda item: (item.get("occurred_at") or "", item["id"]), reverse=True)
            MemoryFileStore._atomic_write(INDEX_PATH, json.dumps(items, ensure_ascii=False, indent=2))
            self._index_signature = self._signature()
            return items

    def index(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._signature() != self._index_signature:
                return self.rebuild_index()
            try:
                items = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
                return items if isinstance(items, list) and all(isinstance(item, dict) and "id" in item for item in items) else self.rebuild_index()
            except (OSError, ValueError):
                return self.rebuild_index()

    def get(self, event_id: str) -> dict[str, Any] | None:
        path = self._path(event_id)
        with self._lock:
            return self._decode(path) if path.exists() else None

    def save(self, data: dict[str, Any], expected_updated_at: float | None = None,
             *, edits: list[dict[str, str]] | None = None,
             merge_event_ids: list[str] | None = None) -> dict[str, Any]:
        with self._lock:
            event_id = str(data.get("id") or uuid.uuid4().hex)
            path = self._path(event_id)
            previous = self._decode(path) if path.exists() else None
            if expected_updated_at is not None and (
                previous is None or previous.get("updated_at") != expected_updated_at
            ):
                raise ValueError("事件记忆已被其他操作修改，请重新读取")
            if edits is not None and "body" in data:
                raise ValueError("body 和 edits 不能同时提供")
            data = {**(previous or {}), **data}
            if edits is not None:
                if previous is None:
                    raise ValueError("新建事件必须提供完整 body，不能使用 edits")
                data["body"] = apply_text_edits(previous["body"], edits)
            if merge_event_ids:
                refs = list(data.get("sources") or [])
                for merged_id in dict.fromkeys(merge_event_ids):
                    if merged_id == event_id:
                        raise ValueError("不能将事件自身作为合并来源")
                    merged = self.get(merged_id)
                    if merged is None:
                        raise ValueError(f"合并来源事件不存在: {merged_id}")
                    for ref in merged.get("sources") or []:
                        if ref not in refs:
                            refs.append(ref)
                data["sources"] = refs
            title = str(data.get("title") or "").strip()
            summary = str(data.get("summary") or "").strip()
            body = str(data.get("body") or "").strip()
            keywords = data.get("keywords") or []
            if not title or not summary or not body:
                raise ValueError("标题、摘要和行动指引不能为空")
            if len(title) > 100 or len(summary) > 300 or len(body) > 6000:
                raise ValueError("事件记忆内容过长")
            if not isinstance(keywords, list) or len(keywords) > 12:
                raise ValueError("关键词最多 12 个")
            occurred_at = str(data.get("occurred_at") if "occurred_at" in data else (previous or {}).get("occurred_at") or "").strip()
            if not occurred_at:
                raise ValueError("事件记忆必须填写事件时间")
            try:
                datetime.fromisoformat(occurred_at)
            except ValueError as exc:
                raise ValueError("事件时间应为 ISO 日期或日期时间") from exc
            sources = data.get("sources") if "sources" in data else (previous or {}).get("sources", [])
            if not isinstance(sources, list):
                raise ValueError("来源必须是列表")
            now = time.time()
            event = {
                "id": event_id,
                "title": title,
                "summary": summary,
                "keywords": [str(item).strip() for item in keywords if str(item).strip()],
                "occurred_at": occurred_at,
                "source_project_id": str(data.get("source_project_id") or (previous or {}).get("source_project_id") or ""),
                "sources": sources,
                "use_count": int((previous or {}).get("use_count", 0)),
                "created_at": (previous or {}).get("created_at", now),
                "updated_at": now,
                "body": body,
            }
            metadata = {key: value for key, value in event.items() if key != "body"}
            document = "---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False) + "---\n\n" + body + "\n"
            MemoryFileStore._atomic_write(path, document)
            self.rebuild_index()
            return event

    def delete(self, event_id: str, expected_updated_at: float | None = None) -> bool:
        with self._lock:
            path = self._path(event_id)
            if not path.exists():
                return False
            if expected_updated_at is not None and self._decode(path).get("updated_at") != expected_updated_at:
                raise ValueError("事件记忆已被其他操作修改，请重新读取")
            path.unlink()
            self.rebuild_index()
            return True

    def remove_session_sources(self, session_id: str) -> None:
        """Detach deleted conversation links while preserving useful memories."""
        with self._lock:
            changed = False
            for path in EVENT_DIR.glob("*.md"):
                event = self._decode(path)
                sources = event.get("sources") or []
                remaining = [source for source in sources if source.get("session_id") != session_id]
                if len(remaining) == len(sources):
                    continue
                event["sources"] = remaining
                event["updated_at"] = time.time()
                metadata = {key: value for key, value in event.items() if key != "body"}
                document = "---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False) + "---\n\n" + event["body"] + "\n"
                MemoryFileStore._atomic_write(path, document)
                changed = True
            if changed:
                self.rebuild_index()

    def record_use(self, event_ids: list[str]) -> None:
        with self._lock:
            changed = False
            for event_id in set(event_ids):
                event = self.get(event_id)
                if event is None:
                    continue
                event["use_count"] = int(event.get("use_count") or 0) + 1
                path = self._path(event_id)
                metadata = {key: value for key, value in event.items() if key != "body"}
                document = "---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False) + "---\n\n" + event["body"] + "\n"
                MemoryFileStore._atomic_write(path, document)
                changed = True
            if changed:
                self.rebuild_index()

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        terms = _terms(query)
        if not terms:
            return []
        scored: list[tuple[float, dict[str, Any]]] = []
        for item in self.index():
            title = _terms(str(item.get("title") or ""))
            summary = _terms(str(item.get("summary") or ""))
            keywords = _terms(" ".join(item.get("keywords") or []))
            relevance = 4 * len(terms & title) + 2 * len(terms & keywords) + len(terms & summary)
            if not relevance:
                continue
            try:
                event_time = datetime.fromisoformat(str(item.get("occurred_at") or "")).timestamp()
            except ValueError:
                event_time = float(item.get("created_at") or 0)
            age_days = max(0, (time.time() - event_time) / 86400)
            score = relevance + min(1.5, math.log1p(int(item.get("use_count") or 0)) * 0.35) + 0.75 / (1 + age_days / 365)
            scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:max(0, limit)]]
