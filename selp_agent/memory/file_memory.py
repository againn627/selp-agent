"""文件化长期记忆存储。

使用 Markdown 文件替代 SQLite 长期记忆表：
- global.md：全局记忆
- projects/{hash}/project.md：项目记忆（无项目时使用 common/project.md）
- memory/rules.md：记忆维护规范（只读，禁止 agent 修改）
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from ..config import COMMON_PROJECT_DIR, USER_DATA_DIR, get_current_project_hash, get_project_dir


RULES_PATH = USER_DATA_DIR / "memory" / "rules.md"
GLOBAL_PATH = USER_DATA_DIR / "memory" / "global.md"


DEFAULT_RULES_CONTENT = """\
# 记忆维护规范

1. 只记录用户明确表达过的信息，不要推测。
2. 每条记忆只写一句简洁的事实，不要类型、标签、重要性等字段。
3. 全局记忆只记跨项目成立的内容（称呼、通用偏好、通用规则）。
4. 项目记忆只记当前项目相关的内容（项目概要、技术栈、规范、用户要求）。
5. 项目记忆与全局记忆冲突时，以项目记忆为准。
6. 新增时追加到列表末尾；修改/删除时只改动对应条目，不要删改本文件。
7. 单个记忆文件总字数不超过 2000 字，超过时请合并、精简或删除已过期条目。
"""


class MemoryFileStore:
    """管理长期记忆的 Markdown 文件读写。"""

    def __init__(self, max_chars: int = 2000):
        self.max_chars = max_chars
        self._ensure_dirs()
        self._ensure_default_rules()

    @staticmethod
    def _ensure_dirs() -> None:
        (USER_DATA_DIR / "memory").mkdir(parents=True, exist_ok=True)
        COMMON_PROJECT_DIR.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _ensure_default_rules() -> None:
        if not RULES_PATH.exists():
            MemoryFileStore._atomic_write(RULES_PATH, DEFAULT_RULES_CONTENT)

    @staticmethod
    def rules_path() -> Path:
        return RULES_PATH

    @staticmethod
    def global_path() -> Path:
        return GLOBAL_PATH

    @staticmethod
    def project_path(hash_id: str | None = None) -> Path:
        if hash_id is None:
            hash_id = get_current_project_hash()
        return get_project_dir(hash_id) / "project.md"

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        """原子写文件：先写临时文件再重命名。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def read(self, scope: str, max_chars: int | None = None) -> str:
        """读取指定范围的记忆文件内容，超过字数限制时从尾部截断。"""
        path = self._path_for(scope)
        if not path.exists():
            return ""
        try:
            content = path.read_text(encoding="utf-8")
        except Exception:
            return ""
        limit = max_chars if max_chars is not None else self.max_chars
        if len(content) > limit:
            truncated = content[:limit]
            return f"{truncated}\n...（记忆文件过长，已截断显示，请主动精简）"
        return content

    def write(self, scope: str, content: str) -> None:
        """写入指定范围的记忆文件。"""
        path = self._path_for(scope)
        self._atomic_write(path, content)

    def exists(self, scope: str) -> bool:
        return self._path_for(scope).exists()

    def ensure_default_memory(self, scope: str) -> None:
        """如果记忆文件不存在，创建带默认标题的空文件。"""
        path = self._path_for(scope)
        if path.exists():
            return
        title = "# 全局记忆\n" if scope == "global" else "# 项目记忆\n"
        self._atomic_write(path, title)

    def _path_for(self, scope: str) -> Path:
        if scope == "rules":
            return RULES_PATH
        if scope == "global":
            return GLOBAL_PATH
        if scope == "project":
            return self.project_path()
        raise ValueError(f"未知的记忆范围: {scope}")
