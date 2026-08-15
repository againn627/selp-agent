from __future__ import annotations

import importlib
from pathlib import Path


def test_default_user_data_dir_is_in_home(monkeypatch) -> None:
    monkeypatch.delenv("SELPA_USER_DATA_DIR", raising=False)

    import selp_agent.config as config

    config = importlib.reload(config)
    assert config.USER_DATA_DIR == Path.home() / ".selp-agent"
    assert config.CONFIG_PATH.parent == config.USER_DATA_DIR


def test_user_data_dir_can_be_overridden(monkeypatch, tmp_path) -> None:
    target = tmp_path / "user-data"
    monkeypatch.setenv("SELPA_USER_DATA_DIR", str(target))

    import selp_agent.config as config

    config = importlib.reload(config)
    assert config.USER_DATA_DIR == target
    assert config.COMMON_PROJECT_DIR == target / "projects" / "common"

    monkeypatch.delenv("SELPA_USER_DATA_DIR", raising=False)
    importlib.reload(config)
