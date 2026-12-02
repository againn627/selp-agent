"""文件化长期记忆存储。

使用 Markdown 文件替代 SQLite 长期记忆表：
- instructions.md：用户指令（用户维护，模型只读，最高优先级）
- global.md：全局记忆
- projects/{hash}/project.md：项目记忆（无项目时使用 common/project.md）
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from pathlib import Path

from ..config import USER_DATA_DIR, get_project_dir
from ..text_edit import replace_text


INSTRUCTIONS_PATH = USER_DATA_DIR / "instructions.md"
GLOBAL_PATH = USER_DATA_DIR / "memory" / "global.md"


def memory_documents_dir(scope: str, project_id: str = "default") -> Path:
    if scope == "global":
        return USER_DATA_DIR / "memory" / "documents"
    if scope == "project":
        return get_project_dir(project_id) / "memory"
    raise ValueError(f"未知的记忆范围: {scope}")


def _apply_memory_edits(content: str, edits: list[dict[str, str]]) -> str:
    if not edits:
        raise ValueError("edits 不能为空")
    fields = {"append": {"action", "new_string"},
              "edit": {"action", "old_string", "new_string"},
              "delete": {"action", "old_string"}}
    for number, edit in enumerate(edits, 1):
        try:
            if not isinstance(edit, dict) or not isinstance(edit.get("action"), str):
                raise ValueError("每项必须提供 action")
            action = edit["action"]
            if action not in fields:
                raise ValueError("action 只能是 append、edit 或 delete")
            if set(edit) != fields[action]:
                raise ValueError(f"{action} 只接受字段：{', '.join(sorted(fields[action]))}")
            if any(not isinstance(value, str) or not value for value in edit.values()):
                raise ValueError("编辑字段必须是非空字符串；删除内容请使用 delete")
            if action == "append":
                new = edit["new_string"]
                if not new.strip():
                    raise ValueError("新增内容不能为空白")
                separator = "\n" if content and not content.endswith(("\n", "\r")) and not new.startswith(("\n", "\r")) else ""
                content += separator + new
            else:
                content = replace_text(content, edit["old_string"], edit["new_string"] if action == "edit" else "")
        except ValueError as exc:
            raise ValueError(f"第 {number} 项编辑：{exc}") from exc
    return content


class MemoryFileStore:
    """管理长期记忆的 Markdown 文件读写。"""
    _write_lock = threading.RLock()

    def __init__(self, project_id: str = "default", max_chars: int = 2000):
        self.project_id = project_id
        self.max_chars = max_chars
        # 用户指令的字数上限与主记忆一致，都是 2000。
        self.instructions_max_chars = 2000
        self._ensure_dirs()

    @staticmethod
    def _ensure_dirs() -> None:
        (USER_DATA_DIR / "memory").mkdir(parents=True, exist_ok=True)
        get_project_dir("default").mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        """原子写文件：先写临时文件再重命名。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(content)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def read(self, scope: str, max_chars: int | None = None) -> str:
        """读取指定范围的记忆文件内容，超过字数限制时从尾部截断。"""
        content = self.read_full(scope)
        limit = max_chars if max_chars is not None else self.max_chars
        if len(content) > limit:
            truncated = content[-limit:]
            return f"...（记忆文件过长，已截断显示，保留最近 {limit} 字符）\n{truncated}"
        return content

    def read_full(self, scope: str) -> str:
        """读取完整记忆文件，供设置页查看和编辑。"""
        path = self.path_for(scope)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def revision(self, scope: str) -> str:
        return hashlib.sha256(self.read_full(scope).encode("utf-8")).hexdigest()

    def read_with_revision(self, scope: str) -> tuple[str, str]:
        with self._write_lock:
            content = self.read_full(scope)
            return content, hashlib.sha256(content.encode("utf-8")).hexdigest()

    def read_instructions(self) -> str:
        """读取用户指令（常驻注入 system），超长从尾部截到 2000 字。"""
        try:
            content = INSTRUCTIONS_PATH.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""
        if len(content) > self.instructions_max_chars:
            return content[-self.instructions_max_chars:]
        return content

    def write_instructions(self, content: str, expected_revision: str | None = None) -> Path:
        """仅供用户设置页保存；模型的 write() 不开放此范围。"""
        with self._write_lock:
            if expected_revision is not None and self.revision("instructions") != expected_revision:
                raise ValueError("用户指令已被其他操作修改，请重新读取")
            if len(content) > self.instructions_max_chars:
                raise ValueError(f"用户指令最多 {self.instructions_max_chars} 字符")
            self._atomic_write(INSTRUCTIONS_PATH, content)
        return INSTRUCTIONS_PATH

    def write(self, scope: str, content: str, expected_revision: str | None = None) -> Path:
        """写入可编辑记忆，并执行与上下文一致的字符数限制。"""
        if scope not in {"global", "project"}:
            raise ValueError(f"不可写入的记忆范围: {scope}")
        path = self.path_for(scope)
        with self._write_lock:
            if expected_revision is not None and self.revision(scope) != expected_revision:
                raise ValueError("记忆已被其他操作修改，请重新读取")
            self._validate_entries(scope, content)
            if len(content) > self.max_chars:
                raise ValueError(
                    f"记忆未写入：内容 {len(content)} 字符，上限 {self.max_chars} 字符，"
                    f"超出 {len(content) - self.max_chars} 字符"
                )
            self._atomic_write(path, content)
        return path

    def edit(self, scope: str, expected_revision: str, edits: list[dict[str, str]]) -> tuple[Path, str]:
        """整批在内存中编辑，校验成功后一次保存，并返回该次写入的版本。"""
        if scope not in {"global", "project"}:
            raise ValueError(f"不可写入的记忆范围: {scope}")
        with self._write_lock:
            if self.revision(scope) != expected_revision:
                raise ValueError("记忆已被其他操作修改，请重新读取")
            content = _apply_memory_edits(self.read_full(scope), edits)
            path = self.write(scope, content, expected_revision=expected_revision)
            return path, hashlib.sha256(content.encode("utf-8")).hexdigest()

    # 单条上限：全局 200 字，项目不限。整份上限由 max_chars 管。
    ENTRY_MAX_CHARS = {"global": 200, "project": 0}

    @classmethod
    def _validate_entries(cls, scope: str, content: str) -> None:
        """只检查单条字数，不要求列表前缀；标题行和空行不算。"""
        limit = cls.ENTRY_MAX_CHARS.get(scope, 0)
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            text = line[2:].strip() if line.startswith("- ") else line
            if limit and len(text) > limit:
                raise ValueError(f"单条记忆最多 {limit} 字，这一条 {len(text)} 字：{text[:30]}")

    def path_for(self, scope: str) -> Path:
        """返回指定范围的记忆文件路径。"""
        if scope == "instructions":
            return INSTRUCTIONS_PATH
        if scope == "global":
            return GLOBAL_PATH
        if scope == "project":
            return get_project_dir(self.project_id) / "project.md"
        raise ValueError(f"未知的记忆范围: {scope}")

    def _path_for(self, scope: str) -> Path:
        """兼容内部旧调用。"""
        return self.path_for(scope)
