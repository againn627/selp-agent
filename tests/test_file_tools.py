from __future__ import annotations

from selp_agent.tools.file import _list_files


def test_list_files_lists_directory_contents(tmp_path) -> None:
    (tmp_path / "example.txt").write_text("ok", encoding="utf-8")

    result = _list_files(str(tmp_path))

    assert "example.txt" in result
