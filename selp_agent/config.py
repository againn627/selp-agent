"""项目配置加载与保存。"""

from __future__ import annotations

import hashlib
import os
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml


USER_DATA_DIR = Path(os.environ.get("SELPA_USER_DATA_DIR", str(Path.home() / ".selp-agent")))
CONFIG_PATH = USER_DATA_DIR / "config.yaml"
PROJECTS_DIR = USER_DATA_DIR / "projects"
COMMON_PROJECT_DIR = PROJECTS_DIR / "common"

DEFAULT_CONFIG: dict[str, Any] = {
    "llm": {
        "active_model_id": "",
        "models": [],
    },
    "agent": {},
    "memory": {
        "db_path": str(COMMON_PROJECT_DIR / "memory.db"),
    },
    "current_project": "",  # 空字符串 = 默认工作区
}


def _hash_path(path: str) -> str:
    """路径哈希（用作项目档案目录名）。"""
    return hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()[:16]


def get_project_dir(hash_id: str) -> Path:
    if not hash_id:
        return COMMON_PROJECT_DIR
    return PROJECTS_DIR / hash_id


def _project_config_path(hash_id: str) -> Path:
    return get_project_dir(hash_id) / "project.yaml"


def _normalize_project_config(data: dict[str, Any] | None = None) -> dict[str, Any]:
    """兼容旧项目配置，并规范化主目录和辅助目录。"""
    raw = data or {}
    main_path = str(raw.get("path", "") or "")
    auxiliary_paths = []
    for item in raw.get("auxiliary_paths", []) or []:
        value = str(item or "")
        if value and value != main_path and value not in auxiliary_paths:
            auxiliary_paths.append(value)
    return {"path": main_path, "auxiliary_paths": auxiliary_paths}


def list_projects() -> list[dict[str, Any]]:
    """列出所有已保存的项目档案。"""
    result = []
    if PROJECTS_DIR.is_dir():
        for d in sorted(PROJECTS_DIR.iterdir()):
            if not d.is_dir():
                continue
            project_yaml = d / "project.yaml"
            if project_yaml.exists():
                with open(project_yaml, encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                normalized = _normalize_project_config(data)
                result.append({
                    "hash_id": d.name,
                    **normalized,
                })
    return result


def load_project_config(hash_id: str) -> dict[str, Any]:
    path = _project_config_path(hash_id)
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return _normalize_project_config(yaml.safe_load(f) or {})
    return _normalize_project_config()


def save_project_config(hash_id: str, cfg: dict[str, Any]) -> None:
    """保存项目档案中的主目录和辅助目录。"""
    project_dir = get_project_dir(hash_id)
    project_dir.mkdir(parents=True, exist_ok=True)
    with open(_project_config_path(hash_id), "w", encoding="utf-8") as f:
        yaml.dump(_normalize_project_config(cfg), f, allow_unicode=True, default_flow_style=False, sort_keys=False)


def delete_project(hash_id: str) -> None:
    """删除项目档案（目录与文件）。"""
    import shutil
    project_dir = get_project_dir(hash_id)
    if project_dir.exists():
        shutil.rmtree(project_dir)


# 压缩与上下文配置
COMPACT_THRESHOLD = 300000
"""超过此 token 数触发历史压缩。"""

KEEP_TOKENS = 80000
"""压缩时保留的最近 token 数。"""


def get_current_project_hash() -> str:
    """返回当前项目哈希，空字符串 = 默认工作区。"""
    cfg = load_config_dict()
    return cfg.get("current_project", "")


def get_work_dir() -> Path:
    """返回当前工作目录：项目路径或用户主目录（默认模式）。"""
    hash_id = get_current_project_hash()
    if hash_id:
        cfg = load_project_config(hash_id)
        project_path = cfg.get("path", "")
        if project_path:
            return Path(project_path).resolve()
    return Path.home()


def get_work_dir_str() -> str:
    return str(get_work_dir())


def get_project_roots(hash_id: str | None = None) -> list[Path]:
    """返回指定项目档案的目录白名单，主目录排在第一位。"""
    project_hash = get_current_project_hash() if hash_id is None else hash_id
    if not project_hash:
        return []
    cfg = load_project_config(project_hash)
    paths = [cfg.get("path", ""), *(cfg.get("auxiliary_paths", []) or [])]
    roots: list[Path] = []
    for item in paths:
        if not item:
            continue
        root = Path(item).expanduser().resolve()
        if root not in roots:
            roots.append(root)
    return roots


def resolve_project_path(path: str) -> Path:
    """默认工作区按用户目录解析；项目模式限制在项目目录集合内。"""
    candidate = Path(path).expanduser()
    project_hash = get_current_project_hash()
    if not project_hash:
        if not candidate.is_absolute():
            candidate = Path.home() / candidate
        return candidate.resolve()

    roots = get_project_roots(project_hash)
    if not roots:
        raise ValueError("当前项目没有可用目录")
    if not candidate.is_absolute():
        candidate = roots[0] / candidate
    resolved = candidate.resolve()
    for root in roots:
        try:
            resolved.relative_to(root)
            return resolved
        except ValueError:
            continue
    raise ValueError(f"路径不在当前项目目录内: {resolved}")


def load_config_dict() -> dict[str, Any]:
    cfg = deepcopy(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = f.read()
        for key, val in os.environ.items():
            raw = raw.replace(f"${{{key}}}", val)
        loaded = yaml.safe_load(raw) or {}
        _deep_merge(cfg, loaded)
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
# 模型配置辅助函数
# ---------------------------------------------------------------------------

def get_models() -> list[dict[str, Any]]:
    """返回所有已保存的模型配置列表。"""
    cfg = load_config_dict()
    return cfg.get("llm", {}).get("models", [])


def get_active_model() -> dict[str, Any] | None:
    """返回当前激活的模型配置，没有则返回 None。"""
    cfg = load_config_dict()
    llm_cfg = cfg.get("llm", {})
    active_id = llm_cfg.get("active_model_id", "")
    for m in llm_cfg.get("models", []):
        if m.get("id") == active_id:
            return m
    return None


def set_active_model(model_id: str) -> None:
    """设置当前激活的模型 ID 并保存。"""
    cfg = load_config_dict()
    cfg.setdefault("llm", {})
    cfg["llm"]["active_model_id"] = model_id
    save_config_dict(cfg)


def save_models(models: list[dict[str, Any]], active_id: str | None = None) -> None:
    """保存完整的模型列表，并可同时更新激活 ID。"""
    cfg = load_config_dict()
    cfg.setdefault("llm", {})
    cfg["llm"]["models"] = models
    if active_id is not None:
        cfg["llm"]["active_model_id"] = active_id
    save_config_dict(cfg)


def generate_model_id() -> str:
    """生成唯一的模型 ID。"""
    return uuid.uuid4().hex[:8]
