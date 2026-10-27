"""User credentials encrypted with the current Windows account's DPAPI."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import time
import uuid
from ctypes import wintypes


def protect(value: str, decrypt: bool = False) -> str:
    if os.name != "nt":
        raise RuntimeError("密码存储需要 Windows DPAPI")
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    raw = base64.b64decode(value) if decrypt else value.encode("utf-8")
    buffer = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    method = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not method(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError()
    try:
        result = ctypes.string_at(target.data, target.size)
        return result.decode("utf-8") if decrypt else base64.b64encode(result).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


class CredentialStore:
    def __init__(self, store):
        self.store = store
        store.execute("""CREATE TABLE IF NOT EXISTS credentials (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL,
            username TEXT NOT NULL, password TEXT NOT NULL, notes TEXT NOT NULL,
            updated_at REAL NOT NULL)""")

    def list(self) -> list[dict]:
        return [dict(row) for row in self.store.fetchall("SELECT id, name, url, username, notes, updated_at FROM credentials ORDER BY name, id")]

    def get(self, credential_id: str) -> dict:
        row = self.store.fetchone("SELECT * FROM credentials WHERE id = ?", (credential_id,))
        if not row:
            raise ValueError(f"密码记录不存在: {credential_id}；可先用 action=list 查看 id")
        return {**dict(row), "password": protect(row["password"], decrypt=True)}

    def _resolve_id(self, credential_id: str = "", name: str = "") -> str:
        """按 id 或名称定位一条记录；名称必须唯一匹配，否则返回候选供模型选择。"""
        credential_id = (credential_id or "").strip()
        if credential_id:
            return credential_id
        name = (name or "").strip()
        if not name:
            raise ValueError("get/delete 需要 credential_id 或 name；可先用 action=list 查看已保存的密码")
        rows = self.store.fetchall("SELECT id, name FROM credentials WHERE name = ?", (name,))
        if len(rows) == 1:
            return rows[0]["id"]
        if len(rows) > 1:
            raise ValueError(f"名称「{name}」对应多条记录，请改用 credential_id："
                             + "、".join(f"{row['name']}({row['id']})" for row in rows))
        candidates = self.store.fetchall("SELECT id, name FROM credentials ORDER BY name, id")
        if not candidates:
            raise ValueError("暂无已保存的密码记录")
        raise ValueError("没有名称为「" + name + "」的记录，现有记录："
                         + "、".join(f"{row['name']}({row['id']})" for row in candidates))

    def save(self, name: str, password: str, username: str = "", url: str = "", notes: str = "", credential_id: str = "") -> dict:
        if not name.strip() or not password:
            raise ValueError("名称和密码不能为空")
        credential_id = credential_id or uuid.uuid4().hex
        self.store.execute("""INSERT INTO credentials VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name, url=excluded.url,
            username=excluded.username, password=excluded.password, notes=excluded.notes, updated_at=excluded.updated_at""",
            (credential_id, name.strip(), url, username, protect(password), notes, time.time()))
        return {"id": credential_id, "name": name}

    def delete(self, credential_id: str) -> None:
        self.store.execute("DELETE FROM credentials WHERE id = ?", (credential_id,))

    def execute(self, action: str, **arguments) -> str:
        if action == "list":
            result = self.list()
        elif action == "get":
            result = self.get(self._resolve_id(arguments.get("credential_id", ""), arguments.get("name", "")))
        elif action == "save":
            result = self.save(**arguments)
        elif action == "delete":
            self.delete(self._resolve_id(arguments.get("credential_id", ""), arguments.get("name", "")))
            result = {"status": "deleted"}
        else:
            raise ValueError("无效操作")
        return json.dumps(result, ensure_ascii=False)
