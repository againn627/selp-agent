"""Record net file changes made by file editing tools during one agent run."""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path

from .tools.file import _is_restricted_path


MAX_FILE_BYTES = 256 * 1024
MAX_DIFF_CHARS = 200_000
MAX_TOTAL_DIFF_CHARS = 2_000_000
MAX_CHANGES = 200
MAX_LINES = 6_000


@dataclass(frozen=True)
class FileState:
    data: bytes | None


def _read_state(path: Path) -> FileState | None:
    try:
        if path.is_symlink() or not path.is_file() or _is_restricted_path(path):
            return None
        stat = path.stat()
        data = None
        if stat.st_size <= MAX_FILE_BYTES:
            with path.open("rb") as file:
                captured = file.read(MAX_FILE_BYTES + 1)
            if len(captured) <= MAX_FILE_BYTES:
                data = captured
        return FileState(data)
    except OSError:
        return None


def _diff(path: Path, before: FileState | None, after: FileState | None) -> dict | None:
    if before == after:
        return None
    if before and after and (before.data is None or after.data is None):
        return None
    kind = "added" if before is None else "deleted" if after is None else "modified"
    result = {"path": str(path), "status": kind, "added": 0, "deleted": 0, "note": "", "diff": ""}
    if (before and before.data is None) or (after and after.data is None):
        result["note"] = "文件过大或超出本轮采集上限，无法展示逐行差异"
        return result
    old_bytes = before.data if before else b""
    new_bytes = after.data if after else b""
    try:
        if b"\0" in old_bytes or b"\0" in new_bytes:
            raise UnicodeError
        old = old_bytes.decode("utf-8").splitlines(keepends=True)
        new = new_bytes.decode("utf-8").splitlines(keepends=True)
    except UnicodeError:
        result["note"] = "二进制文件，无法展示逐行差异"
        return result
    if len(old) > MAX_LINES or len(new) > MAX_LINES:
        result["note"] = "文件行数过多，无法展示逐行差异"
        return result
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=True)
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag != "equal":
            result["deleted"] += b - a
            result["added"] += d - c
    patch = "".join(difflib.unified_diff(old, new, fromfile=f"a/{path.name}", tofile=f"b/{path.name}", n=3))
    if len(patch) > MAX_DIFF_CHARS:
        result["note"] = "差异过长，仅展示前半部分"
        patch = patch[:MAX_DIFF_CHARS]
    result["diff"] = patch
    return result


class ChangeRecorder:
    """Keep the first before-state and latest after-state of edited files."""

    def __init__(self):
        self.before: dict[Path, FileState | None] = {}
        self.after: dict[Path, FileState | None] = {}

    def capture_before(self, path: Path) -> FileState | None:
        return _read_state(path)

    def capture_after(self, path: Path, before: FileState | None) -> None:
        path = path.resolve()
        after = _read_state(path)
        if before == after:
            return
        if path not in self.before:
            self.before[path] = before
        self.after[path] = after

    def finish(self) -> tuple[list[dict], bool]:
        changes = []
        total_diff_chars = 0
        partial = False
        for path in sorted(self.after, key=str):
            # Shell commands may clean up or update a tracked file after its last tool edit.
            change = _diff(path, self.before[path], _read_state(path))
            if change:
                if len(changes) >= MAX_CHANGES:
                    partial = True
                    break
                if total_diff_chars + len(change["diff"]) > MAX_TOTAL_DIFF_CHARS:
                    change["diff"] = ""
                    change["note"] = "本轮差异总量超出上限，无法展示逐行差异"
                    partial = True
                else:
                    total_diff_chars += len(change["diff"])
                changes.append(change)
        return changes, partial
