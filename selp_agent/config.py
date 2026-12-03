"""项目配置加载与保存。"""

from __future__ import annotations

import hashlib
import os
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml


APP_MODE = "installed" if getattr(sys, "frozen", False) else "development"
DEFAULT_BACKEND_PORT = 6790 if APP_MODE == "installed" else 6791
_DEFAULT_DATA_DIR = Path.home() / ".selp-agent" if APP_MODE == "installed" else Path(__file__).resolve().parents[1] / ".selp-agent-data"
USER_DATA_DIR = Path(os.environ.get("SELPA_USER_DATA_DIR", str(_DEFAULT_DATA_DIR))).resolve()
CONFIG_PATH = USER_DATA_DIR / "config.yaml"
SKILLS_DIR = USER_DATA_DIR / "skills"
PROJECTS_DIR = USER_DATA_DIR / "projects"
COMMON_PROJECT_DIR = PROJECTS_DIR / "common"
DATABASE_PATH = USER_DATA_DIR / "data" / "selp-agent.db"

# 压缩配置的可调范围。保留目标始终留出一小段空间用于摘要和固定提示词。
COMPACT_THRESHOLD_MIN = 50_000
COMPACT_THRESHOLD_MAX = 200_000
KEEP_TOKENS_MIN = 20_000
KEEP_TOKENS_MAX = 120_000
COMPACTION_HEADROOM = 10_000

DEFAULT_CONFIG: dict[str, Any] = {
    "llm": {
        "active": None,
        "providers": [],
    },
    "agent": {},
    "ui": {
        "background": {
            "name": "",
            "scrim": 45,
            "blur": 16,
        },
        "speech_enabled": True,
        "closeAction": "ask",
    },
    "memory": {
        "db_path": str(DATABASE_PATH),
        "compact_threshold": 150_000,
        "keep_tokens": 70_000,
    },
}


def _hash_path(path: str) -> str:
    """路径哈希（用作项目档案目录名）。"""
    return hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()[:16]


def get_project_dir(hash_id: str) -> Path:
    if not hash_id:
        return COMMON_PROJECT_DIR
    return PROJECTS_DIR / hash_id


# 压缩与上下文配置
COMPACT_THRESHOLD = 150000
"""超过此 token 数触发历史压缩。"""

KEEP_TOKENS = 70000
"""压缩时保留的最近 token 数。"""


# 背景图遮罩与面板模糊的取值区间（百分比）。遮罩为 0 时文字会直接压在图上，
# 所以下限不放到 0，避免调出完全不可读的界面。
SCRIM_MIN = 30
SCRIM_MAX = 90
BLUR_MIN = 0
BLUR_MAX = 30

# 全局字体缩放的取值区间，和前端滑块保持一致（小 1.0 ~ 最大 1.45）。
FONT_SCALE_MIN = 1.0
FONT_SCALE_MAX = 1.45
FONT_SCALE_DEFAULT = 1.08

# 关闭窗口时的行为：ask=每次询问，quit=直接退出，tray=隐藏到托盘继续运行。
CLOSE_ACTIONS = ("ask", "quit", "tray")
CLOSE_ACTION_DEFAULT = "ask"


def get_ui_settings(ui_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """读取并约束界面配置，返回可直接下发给渲染进程的对象。"""
    ui = ui_config or {}
    raw = ui.get("background")
    background = raw if isinstance(raw, dict) else {}

    name = background.get("name")
    if not isinstance(name, str) or not name:
        name = ""
    else:
        # 配置可能被手工改过，只接受 backgrounds 目录下的平面文件名。
        name = name.replace("\\", "/").rsplit("/", 1)[-1]

    def bounded(key: str, low: int, high: int, fallback: int) -> int:
        try:
            value = int(background.get(key, fallback))
        except (TypeError, ValueError):
            return fallback
        return max(low, min(high, value))

    try:
        font_scale = float(ui.get("fontScale", FONT_SCALE_DEFAULT))
    except (TypeError, ValueError):
        font_scale = FONT_SCALE_DEFAULT
    font_scale = max(FONT_SCALE_MIN, min(FONT_SCALE_MAX, font_scale))

    close_action = ui.get("closeAction", CLOSE_ACTION_DEFAULT)
    if close_action not in CLOSE_ACTIONS:
        close_action = CLOSE_ACTION_DEFAULT

    return {
        "background": {
            "name": name,
            "scrim": bounded("scrim", SCRIM_MIN, SCRIM_MAX, 45),
            "blur": bounded("blur", BLUR_MIN, BLUR_MAX, 16),
        },
        "fontScale": font_scale,
        "speech_enabled": ui.get("speech_enabled", True) is not False,
        "closeAction": close_action,
    }


def get_compaction_settings(memory_config: dict[str, Any] | None = None) -> tuple[int, int]:
    """读取并约束压缩配置，返回 (threshold, keep_tokens)。"""
    config = memory_config or {}
    try:
        threshold = int(config.get("compact_threshold", COMPACT_THRESHOLD))
    except (TypeError, ValueError):
        threshold = COMPACT_THRESHOLD
    threshold = max(COMPACT_THRESHOLD_MIN, min(COMPACT_THRESHOLD_MAX, threshold))

    try:
        keep_tokens = int(config.get("keep_tokens", KEEP_TOKENS))
    except (TypeError, ValueError):
        keep_tokens = KEEP_TOKENS
    max_keep_tokens = min(KEEP_TOKENS_MAX, threshold - COMPACTION_HEADROOM)
    max_keep_tokens = max(KEEP_TOKENS_MIN, max_keep_tokens)
    keep_tokens = max(KEEP_TOKENS_MIN, min(max_keep_tokens, keep_tokens))
    return threshold, keep_tokens


def get_work_dir(project: Any | None = None) -> Path:
    """Return the immutable run's working directory."""
    root = getattr(project, "root_path", "") or ""
    return Path(root).resolve() if root else Path.home()


def resolve_project_path(path: str, project: Any | None = None) -> Path:
    """Resolve relative paths against the immutable project context."""
    candidate = Path(path).expanduser()
    return candidate.resolve() if candidate.is_absolute() else (get_work_dir(project) / candidate).resolve()


def load_config_dict() -> dict[str, Any]:
    cfg = deepcopy(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = f.read()
        for key, val in os.environ.items():
            raw = raw.replace(f"${{{key}}}", val)
        loaded = yaml.safe_load(raw) or {}
        _deep_merge(cfg, loaded)
    active = cfg.get("llm", {}).get("active")
    if isinstance(active, dict) and active.get("reasoning_effort") in (None, "", "default", "none", "off"):
        active["reasoning_effort"] = "high"
    return cfg


def save_config_dict(cfg: dict[str, Any]) -> None:
    merged = deepcopy(DEFAULT_CONFIG)
    _deep_merge(merged, cfg)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.dump(merged, f, allow_unicode=True, default_flow_style=False, sort_keys=False)


def _deep_merge(base: dict[str, Any], incoming: dict[str, Any]) -> None:
    for key, value in incoming.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


# ---------------------------------------------------------------------------
# 提供商配置辅助函数
# ---------------------------------------------------------------------------

def get_providers() -> list[dict[str, Any]]:
    """返回已配置的模型提供商。"""
    return load_config_dict().get("llm", {}).get("providers", [])


def get_active_model() -> tuple[dict[str, Any], str] | None:
    """返回当前提供商和模型 ID。"""
    cfg = load_config_dict()
    llm_cfg = cfg.get("llm", {})
    active = llm_cfg.get("active")
    if not isinstance(active, dict) or not active.get("model_id"):
        return None
    for provider in llm_cfg.get("providers", []):
        if provider.get("id") == active.get("provider_id"):
            return provider, active["model_id"]
    return None


def set_active_model(provider_id: str, model_id: str, reasoning_effort: str = "high") -> None:
    cfg = load_config_dict()
    cfg["llm"] = {
        "providers": cfg["llm"].get("providers", []),
        "active": {"provider_id": provider_id, "model_id": model_id, "reasoning_effort": reasoning_effort},
    }
    save_config_dict(cfg)


def save_providers(providers: list[dict[str, Any]], active: dict[str, str] | None) -> None:
    cfg = load_config_dict()
    cfg["llm"] = {"providers": providers, "active": active}
    save_config_dict(cfg)
