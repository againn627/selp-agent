"""Persistent user requests with cancellable in-process waiters."""
from __future__ import annotations

import json
import threading
import time
import uuid

from jsonschema import Draft202012Validator

from .logging_utils import get_logger

# 请求用户输入后等待响应的最大时长；超时自动取消，避免空表单长期阻塞任务。
USER_INPUT_WAIT_TIMEOUT_SECONDS = 180.0

FIELD_TYPES = {"text", "textarea", "number", "select", "multiselect", "boolean", "password"}


def form_schema(fields: list[dict]) -> dict:
    if len(fields) > 20 or len({f["name"] for f in fields}) != len(fields):
        raise ValueError("表单最多 20 个字段，字段名称不能重复")
    properties = {}
    for field in fields:
        kind = field["type"]
        if kind not in FIELD_TYPES:
            raise ValueError("不支持的表单字段类型")
        spec = {"type": "boolean" if kind == "boolean" else "number" if kind == "number" else "array" if kind == "multiselect" else "string"}
        if kind in {"select", "multiselect"}:
            options = field.get("options", [])
            if not options or not all(isinstance(value, str) for value in options):
                raise ValueError("选择字段必须提供选项")
            if kind == "multiselect":
                spec.update(items={"enum": options}, uniqueItems=True)
            else:
                spec["enum"] = options
        # 所有字段均非必填：有的场景用户没有可填/可选内容，留空也要能提交。
        properties[field["name"]] = spec
    return {"type": "object", "properties": properties, "required": [], "additionalProperties": False}


class InteractionService:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.responses: dict[str, dict] = {}
        self.store.execute("""CREATE TABLE IF NOT EXISTS interactions (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            tool_call_id TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL,
            fields_json TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL)""")
        self.store.execute("UPDATE interactions SET status = 'interrupted' WHERE status = 'pending'")

    def list(self, session_id: str) -> list[dict]:
        rows = self.store.fetchall("SELECT * FROM interactions WHERE session_id = ? ORDER BY created_at", (session_id,))
        return [{**dict(row), "fields": json.loads(row["fields_json"])} for row in rows]

    def list_pending(self) -> list[dict]:
        """跨会话列出仍在等用户填写的请求，供侧栏标记、任务栏角标和系统通知使用。"""
        rows = self.store.fetchall(
            "SELECT id, session_id, title, created_at FROM interactions WHERE status = 'pending' ORDER BY created_at", ())
        return [dict(row) for row in rows]

    def respond(self, request_id: str, session_id: str, status: str, values: dict, note: str = "") -> None:
        with self.lock:
            row = self.store.fetchone("SELECT * FROM interactions WHERE id = ? AND session_id = ?", (request_id, session_id))
            if not row or row["status"] != "pending":
                raise ValueError("表单已处理或任务已结束")
            if status not in {"submitted", "cancelled"}:
                raise ValueError("无效的表单状态")
            if status == "submitted":
                Draft202012Validator(form_schema(json.loads(row["fields_json"]))).validate(values)
            self.store.execute("UPDATE interactions SET status = ? WHERE id = ?", (status, request_id))
            self.responses[request_id] = {
                "status": status,
                "values": values if status == "submitted" else {},
                "note": note.strip() if status == "submitted" else "",
            }

    def request(self, context: dict, title: str, fields: list[dict], message: str = "") -> dict:
        form_schema(fields)
        request_id = uuid.uuid4().hex
        self.store.execute("INSERT INTO interactions VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                           (request_id, context["session_id"], context["tool_call_id"], title, message, json.dumps(fields, ensure_ascii=False), time.time()))
        emit = context.get("on_event")
        if emit:
            emit({"type": "interaction_updated", "request_id": request_id})
        deadline = time.monotonic() + USER_INPUT_WAIT_TIMEOUT_SECONDS
        try:
            while not context.get("cancelled", {}).get("value"):
                with self.lock:
                    response = self.responses.pop(request_id, None)
                if response:
                    return response
                if time.monotonic() >= deadline:
                    get_logger("selp_agent.interactions").warning(
                        "等待用户填写超时(%.0fs): request_id=%s", USER_INPUT_WAIT_TIMEOUT_SECONDS, request_id,
                    )
                    return {"status": "cancelled", "values": {}}
                time.sleep(0.1)
            return {"status": "cancelled", "values": {}}
        finally:
            with self.lock:
                self.responses.pop(request_id, None)
                self.store.execute("UPDATE interactions SET status = 'cancelled' WHERE id = ? AND status = 'pending'", (request_id,))
            if emit:
                emit({"type": "interaction_updated", "request_id": request_id})
