"""Project-bound execution contexts and active run management."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class ProjectContext:
    project_id: str
    name: str
    root_path: Path | None
    auxiliary_paths: tuple[Path, ...] = ()

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "ProjectContext":
        root = record.get("root_path") or record.get("path") or ""
        return cls(
            project_id=record["id"],
            name=record["name"],
            root_path=Path(root).resolve() if root else None,
            auxiliary_paths=tuple(
                Path(path).resolve() for path in record.get("auxiliary_paths", [])
            ),
        )


@dataclass
class RunContext:
    run_id: str
    project: ProjectContext
    session_id: str
    memory: Any
    tools: Any
    llm: Any
    model_id: str
    llm_factory: Callable[[], Any]
    runner: Any | None = None
    cancel_requested: bool = False
    started_at: float = field(default_factory=time.time)


class RunManager:
    def __init__(self, store) -> None:
        self.store = store
        self._runs: dict[str, RunContext] = {}
        self._by_session: dict[str, str] = {}
        self._lock = threading.RLock()

    def create(self, project, session_id, memory, tools, llm, model_id: str,
               llm_factory: Callable[[], Any]) -> RunContext:
        with self._lock:
            existing = self._by_session.get(session_id)
            if existing and existing in self._runs:
                raise ValueError("该会话已有正在运行的任务")
            run = RunContext(
                run_id=uuid.uuid4().hex,
                project=project,
                session_id=session_id,
                memory=memory,
                tools=tools,
                llm=llm,
                model_id=model_id,
                llm_factory=llm_factory,
            )
            self.store.execute(
                """
                INSERT INTO runs (id, project_id, session_id, model_id, status, started_at)
                VALUES (?, ?, ?, ?, 'running', ?)
                """,
                (run.run_id, project.project_id, session_id, model_id, run.started_at),
            )
            self._runs[run.run_id] = run
            self._by_session[session_id] = run.run_id
        return run

    def attach(self, run: RunContext, runner: Any) -> None:
        with self._lock:
            run.runner = runner
            cancel_requested = run.cancel_requested
        if cancel_requested:
            runner.cancel(timeout=0.1)

    def finish(self, run_id: str, status: str, error: str = "") -> None:
        with self._lock:
            run = self._runs.pop(run_id, None)
            if run:
                self._by_session.pop(run.session_id, None)
        self.store.execute(
            "UPDATE runs SET status = ?, error = ?, finished_at = ? WHERE id = ?",
            (status, error or None, time.time(), run_id),
        )

    def cancel_session(self, session_id: str, timeout: float = 3.0) -> bool:
        with self._lock:
            run_id = self._by_session.get(session_id)
            run = self._runs.get(run_id or "")
        if not run:
            return False
        if not run.runner:
            with self._lock:
                run.cancel_requested = True
            return False
        if not run.runner.is_alive():
            return True
        run.runner.cancel(timeout=timeout)
        return not run.runner.is_alive()

    def cancel_project(self, project_id: str) -> bool:
        with self._lock:
            runs = [run for run in self._runs.values() if run.project.project_id == project_id]
        for run in runs:
            if run.runner and run.runner.is_alive():
                run.runner.cancel(timeout=3.0)
        return all(not run.runner or not run.runner.is_alive() for run in runs)

    def cancel_all(self) -> None:
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            if run.runner and run.runner.is_alive():
                run.runner.cancel(timeout=3.0)

    def active_session_ids(self) -> set[str]:
        with self._lock:
            return set(self._by_session)

    def is_running(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._by_session
