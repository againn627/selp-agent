"""Capture a bounded before/after view of files changed during one agent run."""

from __future__ import annotations

import difflib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .agent_runtime import ProjectContext
from .tools.file import _is_restricted_path


MAX_FILES = 10_000
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_DIFF_CHARS = 200_000
MAX_TOTAL_DIFF_CHARS = 2_000_000
MAX_CHANGES = 200
MAX_LINES = 6_000
SKIP_DIRS = {".git", ".svn", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next"}


@dataclass(frozen=True)
class FileState:
    size: int
    modified_ns: int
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
        return FileState(stat.st_size, stat.st_mtime_ns, data)
    except OSError:
        return None


def _paths(root: Path):
    if root.is_file():
        yield root
        return
    if not root.is_dir() or _is_restricted_path(root):
        return
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True, timeout=5, check=False,
        )
        if result.returncode == 0 and len(result.stdout) <= 4 * 1024 * 1024:
            for name in result.stdout.split(b"\0"):
                if name:
                    yield root / os.fsdecode(name)
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    for directory, names, files in os.walk(root):
        names[:] = sorted(name for name in names if name not in SKIP_DIRS and not (Path(directory) / name).is_symlink())
        for name in sorted(files):
            yield Path(directory) / name


def _scan(roots: tuple[Path, ...]) -> tuple[dict[Path, FileState], bool]:
    states: dict[Path, FileState] = {}
    total_bytes = 0
    complete = True
    for root in roots:
        for candidate in _paths(root):
            if len(states) >= MAX_FILES:
                complete = False
                break
            if candidate.is_symlink():
                continue
            path = candidate.resolve()
            if path in states:
                continue
            state = _read_state(path)
            if state is None:
                continue
            if state.data is not None:
                if total_bytes + len(state.data) > MAX_TOTAL_BYTES:
                    state = FileState(state.size, state.modified_ns, None)
                    complete = False
                else:
                    total_bytes += len(state.data)
            states[path] = state
        if len(states) >= MAX_FILES:
            complete = False
            break
    return states, complete


def _diff(path: Path, before: FileState | None, after: FileState | None) -> dict | None:
    if before == after or (before and after and before.data is not None and before.data == after.data):
        return None
    if before and after and before.data is None and after.data is None and (before.size, before.modified_ns) == (after.size, after.modified_ns):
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
    """One recorder per run; file tools may add paths outside the scanned roots."""

    def __init__(self, project: ProjectContext):
        self.roots = tuple(dict.fromkeys(path.resolve() for path in (project.root_path, *project.auxiliary_paths) if path))
        self.before, self.before_complete = _scan(self.roots)
        self.before_complete = self.before_complete and bool(self.roots)
        self.extra: set[Path] = set()

    def capture_before(self, path: Path) -> None:
        path = path.resolve()
        if _is_restricted_path(path):
            return
        self.extra.add(path)
        if path not in self.before:
            state = _read_state(path)
            if state is not None:
                self.before[path] = state

    def finish(self) -> tuple[list[dict], bool]:
        after, after_complete = _scan(self.roots)
        for path in self.extra:
            state = _read_state(path)
            if state is None:
                after.pop(path, None)
            else:
                after[path] = state
        paths = set(self.before) | set(after) if self.before_complete and after_complete else (set(self.before) & set(after)) | self.extra
        changes = []
        total_diff_chars = 0
        partial = not (self.before_complete and after_complete)
        for path in sorted(paths, key=str):
            change = _diff(path, self.before.get(path), after.get(path))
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
