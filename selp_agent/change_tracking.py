"""Record net file changes made by file editing tools during one agent run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .text_edit import compare_text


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
        if path.is_symlink() or not path.is_file():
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
    result = {"path": str(path), "status": kind, "added": 0, "deleted": 0,
              "added_chars": None, "deleted_chars": None, "note": "", "diff": ""}
    if (before and before.data is None) or (after and after.data is None):
        result["note"] = "文件过大或超出本轮采集上限，无法展示逐行差异"
        return result
    old_bytes = before.data if before else b""
    new_bytes = after.data if after else b""
    try:
        if b"\0" in old_bytes or b"\0" in new_bytes:
            raise UnicodeError
        old = old_bytes.decode("utf-8")
        new = new_bytes.decode("utf-8")
    except UnicodeError:
        result["note"] = "二进制文件，无法展示逐行差异"
        return result
    if len(old.splitlines()) > MAX_LINES or len(new.splitlines()) > MAX_LINES:
        result["note"] = "文件行数过多，无法展示逐行差异"
        return result
    result.update(compare_text(old, new, path.name))
    if len(result["diff"]) > MAX_DIFF_CHARS:
        result["note"] = "；".join(filter(None, [result["note"], "差异过长，仅展示前半部分"]))
        result["diff"] = result["diff"][:MAX_DIFF_CHARS]
    return result


class ChangeRecorder:
    """Keep the first before-state and latest after-state of edited files."""

    def __init__(self, store=None, run_id=None):
        self.store, self.run_id = store, run_id
        self.partial = False
        self.before: dict[Path, FileState | None] = {}
        self.after: dict[Path, FileState | None] = {}
        if store and run_id:
            for row in store.fetchall("SELECT path, existed, data FROM run_file_baselines WHERE run_id=?", (run_id,)):
                path = Path(row["path"])
                self.before[path] = FileState(row["data"]) if row["existed"] else None
                self.after[path] = _read_state(path)

    def capture_before(self, path: Path) -> FileState | None:
        return _read_state(path)

    def capture_after(self, path: Path, before: FileState | None) -> None:
        path = path.resolve()
        after = _read_state(path)
        if before == after:
            return
        if path not in self.before:
            if len(self.before) >= MAX_CHANGES:
                self.partial = True
                return
            size = sum(len(state.data) for state in self.before.values() if state and state.data)
            if before and before.data and size + len(before.data) > MAX_TOTAL_DIFF_CHARS:
                before = FileState(None)
                self.partial = True
            self.before[path] = before
            if self.store and self.run_id:
                self.store.execute("INSERT OR IGNORE INTO run_file_baselines VALUES (?, ?, ?, ?)",
                                   (self.run_id, str(path), int(before is not None), before.data if before else None))
        self.after[path] = after

    def finish(self) -> tuple[list[dict], bool]:
        changes = []
        total_diff_chars = 0
        partial = self.partial
        for path in sorted(self.after, key=str):
            # Shell commands may clean up or update a tracked file after its last tool edit.
            change = _diff(path, self.before[path], _read_state(path))
            if change:
                if len(changes) >= MAX_CHANGES:
                    partial = True
                    break
                if total_diff_chars + len(change["diff"]) > MAX_TOTAL_DIFF_CHARS:
                    change["diff"] = ""
                    change["note"] = "；".join(filter(None, [change["note"], "本轮差异总量超出上限，无法展示逐行差异"]))
                    partial = True
                else:
                    total_diff_chars += len(change["diff"])
                changes.append(change)
        return changes, partial
