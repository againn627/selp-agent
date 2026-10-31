"""模块级配置的通用存储。

核心配置（LLM、压缩阈值、界面）仍放 config.yaml；这里只存各个扩展模块自己的
配置，按 (module, key) 存放，新模块接入不需要改后端 schema 或前端接口。

    service:asr: {base_url, token, ...}
    ocr:    {...}

key 以 secret 结尾的值用当前 Windows 账号的 DPAPI 加密存储，避免云端服务的
API Key 明文落在数据库里。
"""
from __future__ import annotations

import json
import time
from typing import Any

from .credentials import protect
from .logging_utils import get_logger


_SECRET_SUFFIX = "secret"


class ModuleConfigStore:
    """通用模块配置表。"""

    def __init__(self, store):
        self.store = store
        self.logger = get_logger("selp_agent.module_config")
        store.execute(
            """CREATE TABLE IF NOT EXISTS module_config (
                module TEXT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (module, key))"""
        )

    @staticmethod
    def _is_secret(key: str) -> bool:
        return key.lower().endswith(_SECRET_SUFFIX)

    def _encode(self, key: str, value: Any) -> str:
        raw = json.dumps(value, ensure_ascii=False)
        return protect(raw) if self._is_secret(key) else raw

    def _decode(self, key: str, raw: str) -> Any:
        if self._is_secret(key):
            raw = protect(raw, decrypt=True)
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            # 非 JSON 的历史值按字符串返回，避免一个坏值让整个模块读不出来
            return raw

    def get_module(self, module: str, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
        """读取一个模块的完整配置；缺省值只补不覆盖。"""
        result = dict(defaults or {})
        try:
            rows = self.store.fetchall(
                "SELECT key, value FROM module_config WHERE module = ?", (module,)
            )
        except Exception as exc:  # 单个模块读失败不影响其他模块
            self.logger.warning("读取模块配置失败: module=%s error=%s", module, exc)
            return result
        for row in rows:
            try:
                result[row["key"]] = self._decode(row["key"], row["value"])
            except Exception as exc:
                self.logger.warning(
                    "解码模块配置失败: module=%s key=%s error=%s", module, row["key"], exc
                )
        return result

    def set_module(self, module: str, values: dict[str, Any]) -> dict[str, Any]:
        """整体写入一个模块的配置；值为 None 的键表示删除。"""
        now = time.time()
        for key, value in values.items():
            if value is None:
                self.store.execute(
                    "DELETE FROM module_config WHERE module = ? AND key = ?", (module, key)
                )
                continue
            self.store.execute(
                """INSERT INTO module_config (module, key, value, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(module, key) DO UPDATE SET value = excluded.value,
                updated_at = excluded.updated_at""",
                (module, key, self._encode(key, value), now),
            )
        self.logger.info("模块配置已保存: module=%s keys=%s", module, list(values))
        return self.get_module(module)

    def list_modules(self) -> list[str]:
        rows = self.store.fetchall("SELECT DISTINCT module FROM module_config ORDER BY module")
        return [row["module"] for row in rows]

    def delete_module(self, module: str) -> None:
        self.store.execute("DELETE FROM module_config WHERE module = ?", (module,))
