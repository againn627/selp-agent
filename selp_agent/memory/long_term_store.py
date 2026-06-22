"""长期记忆存储与规则检索。"""

from __future__ import annotations

import json
import time
from typing import Any


class LongTermStore:
    SMALL_DATA_TYPES = ("user_profile", "preference", "interaction_feedback")
    SCENE_TYPE = "scene_context"

    def __init__(self, db):
        self.db = db
        self.logger = db.logger.getChild("long_term")

    def add_memory(
        self,
        memory_type: str,
        title: str,
        content: str,
        tags: list[str] | None = None,
        importance: int = 50,
    ) -> int:
        now = time.time()
        cursor = self.db.execute(
            """
            INSERT INTO long_term_memories (
                memory_type, title, content, tags_json, importance, last_used_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_type,
                title,
                content,
                json.dumps(tags or [], ensure_ascii=False),
                importance,
                now,
                now,
                now,
            ),
        )
        memory_id = int(cursor.lastrowid)
        self.logger.info(
            "新增长期记忆: memory_id=%s type=%s title=%s",
            memory_id,
            memory_type,
            title,
        )
        return memory_id

    def update_memory(
        self,
        memory_id: int,
        title: str | None = None,
        content: str | None = None,
        tags: list[str] | None = None,
        importance: int | None = None,
    ) -> None:
        now = time.time()
        fields = []
        params: list[Any] = []
        if title is not None:
            fields.append("title = ?")
            params.append(title)
        if content is not None:
            fields.append("content = ?")
            params.append(content)
        if tags is not None:
            fields.append("tags_json = ?")
            params.append(json.dumps(tags, ensure_ascii=False))
        if importance is not None:
            fields.append("importance = ?")
            params.append(importance)
        fields.append("updated_at = ?")
        params.append(now)
        params.append(memory_id)

        self.db.execute(
            f"UPDATE long_term_memories SET {', '.join(fields)} WHERE id = ?",
            tuple(params),
        )
        self.logger.info("更新长期记忆: memory_id=%s", memory_id)

    def find_relevant(
        self,
        query: str,
        tokens: list[str],
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id, memory_type, title, content, tags_json, importance, last_used_at
            FROM long_term_memories
            ORDER BY updated_at DESC
            """,
        )
        candidates = []
        for row in rows:
            score = self._score_row(row, query, tokens)
            if score <= 0:
                continue
            candidates.append((score, row))

        candidates.sort(key=lambda item: (-item[0], -int(item[1]["importance"] or 0)))
        selected = [self._row_to_memory(row) for _, row in candidates[:limit]]
        if selected:
            self.touch_memories([item["id"] for item in selected])
        self.logger.info(
            "长期记忆检索: query=%s result_count=%s",
            query[:80],
            len(selected),
        )
        return selected

    def find_small_data_memories(self) -> list[dict[str, Any]]:
        """全量读取小数据类：user_profile / preference / interaction_feedback"""
        rows = self.db.fetchall(
            """
            SELECT id, memory_type, title, content, tags_json, importance, last_used_at, updated_at
            FROM long_term_memories
            WHERE memory_type IN (?, ?, ?)
            ORDER BY importance DESC, updated_at DESC
            """,
            self.SMALL_DATA_TYPES,
        )
        return [self._row_to_memory(row) for row in rows]

    def find_scene_context(
        self,
        query: str,
        tokens: list[str],
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """关键词检索场景上下文类记忆，初筛保留 limit 条"""
        rows = self.db.fetchall(
            """
            SELECT id, memory_type, title, content, tags_json, importance, last_used_at, updated_at
            FROM long_term_memories
            WHERE memory_type = ?
            """,
            (self.SCENE_TYPE,),
        )
        candidates = []
        for row in rows:
            score = self._score_row(row, query, tokens)
            if score <= 0:
                continue
            candidates.append((score, row))

        candidates.sort(key=lambda item: (-item[0], -int(item[1]["importance"] or 0)))
        selected = [self._row_to_memory(row) for _, row in candidates[:limit]]
        if selected:
            self.touch_memories([item["id"] for item in selected])
        return selected

    def search_for_dedup(
        self,
        memory_type: str,
        tags: list[str],
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """根据标签检索可能重复/冲突的现有记忆（同类型优先，也查其他类型）"""
        # 同类型优先
        same_type_rows = self.db.fetchall(
            """
            SELECT id, memory_type, title, content, tags_json, importance, updated_at
            FROM long_term_memories
            WHERE memory_type = ?
            ORDER BY updated_at DESC
            """,
            (memory_type,),
        )
        # 其他类型也查少量
        other_type_rows = self.db.fetchall(
            """
            SELECT id, memory_type, title, content, tags_json, importance, updated_at
            FROM long_term_memories
            WHERE memory_type != ?
            ORDER BY updated_at DESC
            LIMIT 10
            """,
            (memory_type,),
        )
        all_rows = same_type_rows + other_type_rows

        candidates = []
        for row in all_rows:
            score = self._score_tags(row, tags)
            if score <= 0:
                continue
            candidates.append((score, row))

        candidates.sort(key=lambda item: -item[0])
        return [self._row_to_memory(row) for _, row in candidates[:limit]]

    def touch_memories(self, memory_ids: list[int]) -> None:
        if not memory_ids:
            return
        now = time.time()
        self.db.executemany(
            "UPDATE long_term_memories SET last_used_at = ?, updated_at = ? WHERE id = ?",
            [(now, now, memory_id) for memory_id in memory_ids],
        )

    def _score_row(self, row, query: str, tokens: list[str]) -> int:
        score = 0
        query_lower = (query or "").lower()
        tokens_lower = [t.lower() for t in (tokens or []) if t]
        all_terms = ([query_lower] + tokens_lower) if query_lower else tokens_lower

        # tags 权重 +20
        tags = json.loads(row["tags_json"] or "[]")
        for tag in tags:
            tag_lower = tag.lower()
            for term in all_terms:
                if term in tag_lower:
                    score += 20
                    break

        # title 权重 +2
        title = (row["title"] or "").lower()
        for term in all_terms:
            if term in title:
                score += 2

        # content 权重 +1
        content = (row["content"] or "").lower()
        for term in all_terms:
            if term in content:
                score += 1

        # 时间加权
        updated_at = row["updated_at"] or 0
        if updated_at:
            age_days = (time.time() - updated_at) / 86400
            if age_days <= 7:
                score += 3
            elif age_days <= 30:
                score += 1

        # importance
        score += int(row["importance"] or 0) // 20
        return score

    def _score_tags(self, row, tags: list[str]) -> int:
        """用标签匹配评分，用于去重检索"""
        row_tags = json.loads(row["tags_json"] or "[]")
        row_title = (row["title"] or "").lower()
        row_content = (row["content"] or "").lower()
        score = 0
        for tag in tags:
            tag_lower = tag.lower()
            # tags 权重 +20
            for rt in row_tags:
                if tag_lower in rt.lower() or rt.lower() in tag_lower:
                    score += 20
                    break
            # title 权重 +2
            if tag_lower in row_title:
                score += 2
            # content 权重 +1
            if tag_lower in row_content:
                score += 1
        return score

    def _row_to_memory(self, row) -> dict[str, Any]:
        d = dict(row) if not isinstance(row, dict) else row
        return {
            "id": d["id"],
            "memory_type": d["memory_type"],
            "title": d["title"],
            "content": d["content"],
            "tags": json.loads(d.get("tags_json") or "[]"),
            "importance": d.get("importance") or 0,
            "updated_at": d.get("updated_at", 0),
        }
