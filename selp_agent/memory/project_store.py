"""Project metadata stored in the shared application database."""

from __future__ import annotations

import json
import time
from typing import Any


class ProjectStore:
    def __init__(self, db) -> None:
        self.db = db

    def ensure_default(self) -> None:
        now = time.time()
        self.db.execute(
            """
            INSERT OR IGNORE INTO projects
                (id, name, root_path, auxiliary_paths_json, enabled, sort_order, created_at, updated_at)
            VALUES ('default', '默认工作区', '', '[]', 1, 0, ?, ?)
            """,
            (now, now),
        )

    def upsert(
        self,
        project_id: str,
        name: str,
        root_path: str,
        auxiliary_paths: list[str],
    ) -> dict[str, Any]:
        now = time.time()
        self.db.execute(
            """
            INSERT INTO projects
                (id, name, root_path, auxiliary_paths_json, enabled, sort_order, created_at, updated_at)
            VALUES (
                ?, ?, ?, ?, 1,
                (SELECT COALESCE(MAX(sort_order), -1) + 1 FROM projects),
                ?, ?
            )
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                root_path = excluded.root_path,
                auxiliary_paths_json = excluded.auxiliary_paths_json,
                updated_at = excluded.updated_at
            """,
            (project_id, name, root_path, json.dumps(auxiliary_paths, ensure_ascii=False), now, now),
        )
        return self.get(project_id)  # type: ignore[return-value]

    def get(self, project_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT id, name, root_path, auxiliary_paths_json, enabled, sort_order, created_at, updated_at
            FROM projects WHERE id = ?
            """,
            (project_id,),
        )
        return self._row(row) if row else None

    def list_all(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id, name, root_path, auxiliary_paths_json, enabled, sort_order, created_at, updated_at
            FROM projects ORDER BY sort_order ASC, created_at ASC, id ASC
            """
        )
        return [self._row(row) for row in rows]

    def set_order(self, project_ids: list[str]) -> None:
        if len(project_ids) != len(set(project_ids)):
            raise ValueError("项目排序中存在重复项目")

        with self.db.transaction() as conn:
            existing_ids = {row["id"] for row in conn.execute("SELECT id FROM projects")}
            if set(project_ids) != existing_ids:
                raise ValueError("项目排序必须包含全部项目")
            conn.executemany(
                "UPDATE projects SET sort_order = ? WHERE id = ?",
                [(index, project_id) for index, project_id in enumerate(project_ids)],
            )

    def set_enabled(self, project_id: str, enabled: bool) -> bool:
        cursor = self.db.execute(
            "UPDATE projects SET enabled = ?, updated_at = ? WHERE id = ?",
            (int(enabled), time.time(), project_id),
        )
        return cursor.rowcount > 0

    def delete(self, project_id: str) -> bool:
        cursor = self.db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        return cursor.rowcount > 0

    @staticmethod
    def _row(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "hash_id": row["id"],
            "name": row["name"],
            "path": row["root_path"],
            "root_path": row["root_path"],
            "auxiliary_paths": json.loads(row["auxiliary_paths_json"] or "[]"),
            "enabled": bool(row["enabled"]),
            "sort_order": row["sort_order"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
