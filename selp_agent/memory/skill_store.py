"""标准 Agent Skill 文件存储。"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..config import SKILLS_DIR
from ..logging_utils import get_logger


_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_DISABLED_MARKER = ".disabled"


@dataclass
class SkillMeta:
    name: str
    description: str
    path: Path
    enabled: bool


class SkillFileStore:
    """读取、创建和安装包含 SKILL.md 的标准 Skill 目录。"""

    def __init__(self, root: str | None = None):
        self.root = Path(root or SKILLS_DIR).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.logger = get_logger("selp_agent.memory.skill_store")
        self._meta: dict[str, SkillMeta] = {}
        self._load_meta()

    def _load_meta(self) -> None:
        self._meta.clear()
        for skill_dir in self.root.iterdir():
            if not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue
            try:
                data = self._read_metadata(skill_md)
                self._meta[data["name"]] = SkillMeta(
                    name=data["name"],
                    description=data["description"],
                    path=skill_dir,
                    enabled=not (skill_dir / _DISABLED_MARKER).exists(),
                )
            except (OSError, ValueError, yaml.YAMLError) as exc:
                self.logger.warning("加载 Skill 失败: %s error=%s", skill_dir, exc)

    @staticmethod
    def _read_metadata(skill_md: Path) -> dict[str, str]:
        return SkillFileStore._parse_metadata(skill_md.read_text(encoding="utf-8"))

    @staticmethod
    def _parse_metadata(content: str) -> dict[str, str]:
        if not content.startswith("---"):
            raise ValueError("SKILL.md 必须以 YAML frontmatter 开始")
        parts = content.split("---", 2)
        if len(parts) != 3:
            raise ValueError("SKILL.md 缺少完整 YAML frontmatter")
        frontmatter = yaml.safe_load(parts[1]) or {}
        if not isinstance(frontmatter, dict):
            raise ValueError("SKILL.md frontmatter 必须是对象")
        name = str(frontmatter.get("name") or "").strip()
        description = str(frontmatter.get("description") or "").strip()
        if not name:
            raise ValueError("Skill 缺少 name")
        if not _NAME_RE.fullmatch(name) or "--" in name:
            raise ValueError("Skill name 只能使用小写字母、数字和单个连字符")
        if len(name) > 64:
            raise ValueError("Skill name 不能超过 64 个字符")
        if not description:
            raise ValueError("Skill 缺少 description")
        if len(description) > 1024:
            raise ValueError("Skill description 不能超过 1024 个字符")
        return {"name": name, "description": description}

    @staticmethod
    def _safe_relative_path(name: str) -> Path:
        path = Path(name)
        if not name or path.is_absolute() or ".." in path.parts:
            raise ValueError(f"Skill 文件路径不合法: {name}")
        return path

    def _install_directory(self, source: Path) -> SkillMeta:
        if not source.is_dir():
            raise ValueError(f"Skill 源目录不存在: {source}")
        skill_md = source / "SKILL.md"
        if not skill_md.is_file():
            raise ValueError("Skill 源目录缺少 SKILL.md")
        data = self._read_metadata(skill_md)
        destination = self.root / data["name"]
        if source == destination:
            (destination / _DISABLED_MARKER).unlink(missing_ok=True)
            meta = SkillMeta(
                name=data["name"], description=data["description"], path=destination, enabled=True
            )
            self._meta[meta.name] = meta
            return meta
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(source, destination)
        (destination / _DISABLED_MARKER).unlink(missing_ok=True)
        meta = SkillMeta(
            name=data["name"], description=data["description"], path=destination, enabled=True
        )
        self._meta[meta.name] = meta
        self.logger.info("Skill 已安装: name=%s source=%s", meta.name, source)
        return meta

    def install(self, source_dir: str) -> dict[str, str]:
        """安装一个已下载到本地的 Skill 目录。"""
        return self._meta_result(self._install_directory(Path(source_dir).expanduser().resolve()))

    def save(self, skill_md: str, files: dict[str, str] | None = None) -> dict[str, str]:
        """保存对话生成的 Skill，并返回其元数据。

        只覆盖 SKILL.md 与 files 中列出的文件，其它已有文件（如 scripts/）原样保留；
        批量整理脚本应改用文件工具直接写入 get_by_name 返回的目录。整体重建会清空
        既有脚本，已废弃。enabled 状态也保持不变，不因保存而重新启用已禁用的 skill。
        """
        data = self._parse_metadata(skill_md)
        destination = self.root / data["name"]
        # 先校验所有文件路径，避免写到一半才失败。
        prepared: list[tuple[Path, str]] = []
        for relative_name, content in (files or {}).items():
            relative = self._safe_relative_path(relative_name)
            if relative == Path("SKILL.md"):
                raise ValueError("files 不能覆盖根目录的 SKILL.md")
            prepared.append((destination / relative, content))
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "SKILL.md").write_text(skill_md, encoding="utf-8")
        for target, content in prepared:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        meta = SkillMeta(
            name=data["name"], description=data["description"], path=destination,
            enabled=not (destination / _DISABLED_MARKER).exists(),
        )
        self._meta[meta.name] = meta
        self.logger.info("Skill 已保存: name=%s", meta.name)
        return self._meta_result(meta)

    @staticmethod
    def _meta_result(meta: SkillMeta) -> dict[str, str]:
        return {"name": meta.name, "description": meta.description}

    def get_by_name(self, name: str) -> dict[str, Any] | None:
        meta = self._meta.get(name)
        if meta is None:
            lowered = name.lower()
            matches = [m for m in self._meta.values() if lowered in m.name.lower()]
            meta = sorted(matches, key=lambda item: len(item.name))[0] if matches else None
        if meta is None:
            return None
        try:
            skill_md = (meta.path / "SKILL.md").read_text(encoding="utf-8")
        except OSError as exc:
            self.logger.warning("读取 SKILL.md 失败: %s error=%s", meta.path, exc)
            return None
        return {
            "name": meta.name,
            "description": meta.description,
            "enabled": meta.enabled,
            "path": str(meta.path),
            "skill_md": skill_md,
        }

    def list_all(self) -> list[dict[str, Any]]:
        return [
            {"name": m.name, "description": m.description, "enabled": m.enabled}
            for m in self._meta.values()
        ]

    def list_enabled(self) -> list[dict[str, str]]:
        return [
            {"name": m.name, "description": m.description}
            for m in self._meta.values()
            if m.enabled
        ]

    def set_enabled(self, name: str, enabled: bool) -> bool:
        meta = self._meta.get(name)
        if meta is None:
            return False
        marker = meta.path / _DISABLED_MARKER
        if enabled:
            marker.unlink(missing_ok=True)
        else:
            marker.touch()
        meta.enabled = enabled
        self.logger.info("Skill 状态已更新: name=%s enabled=%s", name, enabled)
        return True

    def delete(self, name: str) -> bool:
        meta = self._meta.get(name)
        if meta is None:
            return False
        shutil.rmtree(meta.path, ignore_errors=True)
        del self._meta[name]
        self.logger.info("Skill 已删除: name=%s", name)
        return True
