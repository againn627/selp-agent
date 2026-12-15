"""标准 Agent Skill 文件存储。"""

from __future__ import annotations

import re
import shutil
import tempfile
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
            except (OSError, ValueError) as exc:
                self.logger.warning("加载 Skill 失败: %s error=%s", skill_dir, exc)

    @staticmethod
    def _read_metadata(skill_md: Path) -> dict[str, str]:
        return SkillFileStore._parse_metadata(skill_md.read_text(encoding="utf-8"))

    @staticmethod
    def _parse_metadata(content: str) -> dict[str, str]:
        content = content.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        if not content.startswith("---"):
            raise ValueError("SKILL.md 必须以 YAML frontmatter 开始")
        parts = re.split(r"(?m)^---[ \t]*$", content, maxsplit=2)
        if len(parts) != 3 or parts[0]:
            raise ValueError("SKILL.md 的 YAML 头部必须用两行独立的 --- 包围")
        try:
            frontmatter = yaml.safe_load(parts[1]) or {}
        except yaml.YAMLError as exc:
            raise ValueError(f"SKILL.md YAML 格式错误: {exc}") from exc
        if not isinstance(frontmatter, dict):
            raise ValueError("SKILL.md frontmatter 必须是对象")
        name = frontmatter.get("name", "")
        description = frontmatter.get("description", "")
        if not isinstance(name, str) or not isinstance(description, str):
            raise ValueError("Skill name 和 description 必须是文本，必要时用引号包围")
        name, description = name.strip(), description.strip()
        if not name:
            raise ValueError("Skill 缺少 name")
        if len(name) > 64:
            raise ValueError("Skill name 不能超过 64 个字符")
        if not _NAME_RE.fullmatch(name) or "--" in name:
            raise ValueError("Skill name 只能使用小写字母、数字和单个连字符，首尾不能是连字符")
        if not description:
            raise ValueError("Skill 缺少 description")
        if len(description) > 1024:
            raise ValueError("Skill description 不能超过 1024 个字符")
        return {"name": name, "description": description}

    @staticmethod
    def validate_write(path: Path, content: str) -> None:
        """只约束已管理目录的入口文件，临时目录由安装时校验。"""
        if path.name.lower() != "skill.md" or path.parent.parent != SKILLS_DIR:
            return
        data = SkillFileStore._parse_metadata(content)
        if data["name"] != path.parent.name:
            raise ValueError(f"Skill name 必须与目录名 {path.parent.name} 一致")

    def install(self, source_dir: str, *, overwrite: bool = False) -> dict[str, Any]:
        """就地校验或安装完整目录。只有显式覆盖才替换已有目录。"""
        source = Path(source_dir).expanduser().resolve()
        if not source.is_dir():
            raise ValueError(f"Skill 源目录不存在: {source}")
        skill_md = source / "SKILL.md"
        if not skill_md.is_file():
            raise ValueError("Skill 源目录缺少 SKILL.md")
        data = self._read_metadata(skill_md)
        name = data["name"]
        destination = self.root / name
        if destination.resolve() != destination:
            raise ValueError("Skill 安装目标不能是目录链接")
        existing = self._meta.get(name)
        if existing and existing.path != destination and existing.path.exists():
            raise ValueError(f"同名 Skill 已存在于 {existing.path}，请先核对目录名")
        if source != destination:
            if source.is_relative_to(destination) or destination.is_relative_to(source):
                raise ValueError("Skill 源目录和安装目录不能互相包含")
            if destination.exists() and not overwrite:
                raise ValueError(f"Skill {name} 已存在，局部修改请用 edit_file。整包替换需显式设置 overwrite=true")
            if destination.exists() and not destination.is_dir():
                raise ValueError(f"Skill 安装目标不是目录: {destination}")
            self._copy_directory(source, destination, data, overwrite)
        enabled = not (destination / _DISABLED_MARKER).exists()
        self._meta[name] = SkillMeta(name, data["description"], destination, enabled)
        self.logger.info("Skill 已安装: name=%s source=%s", name, source)
        return {**data, "path": str(destination), "enabled": enabled}

    def _copy_directory(self, source: Path, destination: Path, data: dict[str, str], overwrite: bool) -> None:
        # 暂存层不直接含 SKILL.md，其他会话扫描时不会误加载半成品。
        work = Path(tempfile.mkdtemp(prefix=".install-", dir=self.root))
        staged, backup = work / "new", work / "old"
        try:
            shutil.copytree(source, staged)
            if self._read_metadata(staged / "SKILL.md") != data:
                raise ValueError("复制过程中 Skill 信息发生变化，请核对后重试")
            marker = staged / _DISABLED_MARKER
            marker.unlink(missing_ok=True)
            if destination.exists():
                if not overwrite:
                    raise ValueError(f"Skill {destination.name} 已存在")
                if (destination / _DISABLED_MARKER).exists():
                    marker.touch()
                destination.rename(backup)
            try:
                staged.rename(destination)
            except OSError:
                if backup.exists():
                    backup.rename(destination)
                raise
        except Exception:
            # 回滚失败时保留旧目录，绝不在清理临时文件时删除它。
            if backup.exists():
                self.logger.error("Skill 回滚失败，旧目录保留在 %s", backup)
            else:
                shutil.rmtree(work, ignore_errors=True)
            raise
        shutil.rmtree(work, ignore_errors=True)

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
            # 文件工具可能在本轮已更新描述。返回与当前正文一致的元数据。
            data = self._parse_metadata(skill_md)
        except (OSError, ValueError) as exc:
            self.logger.warning("读取 SKILL.md 失败: %s error=%s", meta.path, exc)
            return None
        return {
            **data,
            "enabled": not (meta.path / _DISABLED_MARKER).exists(),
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
