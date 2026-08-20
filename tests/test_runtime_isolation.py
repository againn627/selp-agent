from __future__ import annotations

from pathlib import Path

import pytest

from selp_agent.agent_runtime import ProjectContext, RunManager
from selp_agent.config import resolve_project_path
from selp_agent.memory.store import MemoryStore


def add_project(store: MemoryStore, project_id: str, root: Path) -> dict:
    root.mkdir()
    return store.projects.upsert(project_id, project_id, str(root), [])


def test_sessions_are_project_bound_and_project_delete_cascades(tmp_path: Path) -> None:
    store = MemoryStore(str(tmp_path / "data" / "selp-agent.db"))
    try:
        add_project(store, "project-a", tmp_path / "a")
        add_project(store, "project-b", tmp_path / "b")
        session_a = store.sessions.create_session("project-a", "A")
        session_b = store.sessions.create_session("project-b", "B")
        store.sessions.add_message(session_a, "user", "user", "message-a")
        store.sessions.add_message(session_b, "user", "user", "message-b")

        assert [item["id"] for item in store.sessions.list_sessions(project_id="project-a")] == [session_a]
        assert store.projects.set_enabled("project-a", False)
        assert store.sessions.get_session(session_a) is not None
        assert store.projects.delete("project-a")
        assert store.sessions.get_session(session_a) is None
        assert store.fetchone("SELECT COUNT(*) AS n FROM messages WHERE session_id = ?", (session_a,))["n"] == 0
        assert store.sessions.get_session(session_b) is not None
    finally:
        store.close()


def test_project_context_resolves_relative_paths_but_allows_explicit_absolute_paths(tmp_path: Path) -> None:
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    project_a = ProjectContext("a", "A", root_a)
    project_b = ProjectContext("b", "B", root_b)

    assert resolve_project_path("src/app.ts", project_a) == root_a / "src" / "app.ts"
    assert resolve_project_path("src/app.ts", project_b) == root_b / "src" / "app.ts"
    assert resolve_project_path(str(root_b / "shared.txt"), project_a) == root_b / "shared.txt"


def test_run_manager_allows_parallel_sessions_but_not_duplicate_session(tmp_path: Path) -> None:
    store = MemoryStore(str(tmp_path / "data" / "selp-agent.db"))
    try:
        record_a = add_project(store, "project-a", tmp_path / "a")
        record_b = add_project(store, "project-b", tmp_path / "b")
        session_a = store.sessions.create_session("project-a", "A")
        session_b = store.sessions.create_session("project-b", "B")
        manager = RunManager(store)

        run_a = manager.create(ProjectContext.from_record(record_a), session_a, object(), object(), object(), "model")
        run_b = manager.create(ProjectContext.from_record(record_b), session_b, object(), object(), object(), "model")

        assert manager.active_session_ids() == {session_a, session_b}
        with pytest.raises(ValueError, match="正在运行"):
            manager.create(ProjectContext.from_record(record_a), session_a, object(), object(), object(), "model")

        manager.finish(run_a.run_id, "completed")
        manager.finish(run_b.run_id, "completed")
        assert not manager.active_session_ids()
    finally:
        store.close()


def test_rewind_latest_message_only_allows_read_only_tools(tmp_path: Path) -> None:
    store = MemoryStore(str(tmp_path / "data" / "selp-agent.db"))
    try:
        session_id = store.sessions.create_session("default", "重发测试")
        first_user = store.sessions.add_message(session_id, "user", "user", "查看文件")
        store.sessions.add_message(
            session_id, "assistant", "tool_call", "", "read_file", {}, "read-1"
        )
        store.sessions.add_message(
            session_id, "tool", "tool_result", "内容", "read_file", {}, "read-1"
        )
        store.sessions.add_message(session_id, "assistant", "assistant", "结果")

        text = store.sessions.rewind_latest_user_message(
            session_id, first_user, {"read_file"}
        )
        assert text == "查看文件"
        assert store.sessions.get_messages_since(session_id) == []

        second_user = store.sessions.add_message(session_id, "user", "user", "修改文件")
        store.sessions.add_message(
            session_id, "assistant", "tool_call", "", "edit_file", {}, "edit-1"
        )
        with pytest.raises(ValueError, match="不能重新编辑"):
            store.sessions.rewind_latest_user_message(
                session_id, second_user, {"read_file"}
            )
    finally:
        store.close()


def test_project_order_is_persisted_independently_from_visibility(tmp_path: Path) -> None:
    db_path = str(tmp_path / "data" / "selp-agent.db")
    store = MemoryStore(db_path)
    try:
        add_project(store, "project-a", tmp_path / "a")
        add_project(store, "project-b", tmp_path / "b")
        expected = ["project-b", "default", "project-a"]

        store.projects.set_order(expected)
        assert [project["id"] for project in store.projects.list_all()] == expected

        assert store.projects.set_enabled("default", False)
        assert [project["id"] for project in store.projects.list_all()] == expected

        with pytest.raises(ValueError, match="重复"):
            store.projects.set_order(["project-a", "project-a", "project-b"])
        with pytest.raises(ValueError, match="全部项目"):
            store.projects.set_order(["project-a", "project-b"])

        store.close()
        store = MemoryStore(db_path)
        assert [project["id"] for project in store.projects.list_all()] == expected
    finally:
        store.close()
