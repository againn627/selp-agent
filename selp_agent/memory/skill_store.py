"""Skill 纯文件存储与检索。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import USER_DATA_DIR
from ..logging_utils import get_logger
from .search_utils import score_haystack


@dataclass
class SkillMeta:
    name: str
    description: str
    path: Path


class SkillFileStore:
    def __init__(self, root: str | None = None):
        if root is None:
            root = str(USER_DATA_DIR / "skills")
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.logger = get_logger("selp_agent.memory.skill_store")
        self._meta: dict[str, SkillMeta] = {}
        self._load_meta()

    def _load_meta(self) -> None:
        """启动时只读 skill.json，构建轻量索引。"""
        for skill_dir in self.root.iterdir():
            if not skill_dir.is_dir():
                continue
            meta_path = skill_dir / "skill.json"
            if not meta_path.exists():
                continue
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                name = str(data.get("name") or "").strip()
                if not name:
                    continue
                self._meta[name] = SkillMeta(
                    name=name,
                    description=str(data.get("description") or "").strip(),
                    path=skill_dir,
                )
            except (json.JSONDecodeError, OSError) as exc:
                self.logger.warning("加载 skill 元数据失败: %s error=%s", skill_dir, exc)

    def upsert(
        self,
        name: str,
        description: str,
        readme: str = "",
        scripts: dict[str, str] | None = None,
        old_name: str = "",
    ) -> None:
        """保存或更新 skill。old_name 有值时先删除旧目录。"""
        if old_name and old_name != name and old_name in self._meta:
            self.delete(old_name)

        skill_dir = self.root / name
        skill_dir.mkdir(parents=True, exist_ok=True)
        scripts_dir = skill_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)

        meta = {"name": name, "description": description}
        self._atomic_write(skill_dir / "skill.json", json.dumps(meta, ensure_ascii=False, indent=2))
        self._atomic_write(skill_dir / "README.md", readme)

        if scripts is not None:
            for f in scripts_dir.iterdir():
                if f.suffix == ".py":
                    f.unlink(missing_ok=True)
            for script_name, content in scripts.items():
                safe_name = self._safe_script_name(script_name)
                if safe_name:
                    self._atomic_write(scripts_dir / safe_name, content)

        self._meta[name] = SkillMeta(name=name, description=description, path=skill_dir)
        self.logger.info("Skill 已保存: name=%s scripts=%s", name, len(scripts or {}))

    def delete(self, name: str) -> bool:
        """删除 skill 目录及内存索引。"""
        meta = self._meta.pop(name, None)
        if meta and meta.path.exists():
            import shutil

            shutil.rmtree(meta.path, ignore_errors=True)
            self.logger.info("Skill 已删除: name=%s", name)
            return True
        return False

    def get_by_name(self, name: str) -> dict[str, Any] | None:
        """返回完整 skill（含 readme 和 scripts）。支持模糊匹配。"""
        meta = self._meta.get(name)
        if meta is None:
            name_lower = name.lower()
            candidates = []
            for skill_name, m in self._meta.items():
                skill_lower = skill_name.lower()
                if name_lower in skill_lower or skill_lower in name_lower:
                    candidates.append((len(skill_name), m))
            if candidates:
                candidates.sort(key=lambda x: x[0])
                meta = candidates[0][1]
            else:
                return None

        return {
            "name": meta.name,
            "description": meta.description,
            "readme": self._load_readme(meta.name),
            "scripts": self._load_scripts(meta.name),
        }

    def get_readme(self, name: str) -> str:
        """读取指定 skill 的 README.md。"""
        meta = self._meta.get(name)
        if not meta:
            return ""
        return self._load_readme(meta.name)

    def get_script_path(self, name: str, script_name: str) -> Path | None:
        """安全获取脚本路径。返回 None 表示不合法或不存在。"""
        meta = self._meta.get(name)
        if not meta:
            return None
        safe = self._safe_script_name(script_name)
        if not safe:
            return None
        script_path = (meta.path / "scripts" / safe).resolve()
        expected_root = (meta.path / "scripts").resolve()
        try:
            script_path.relative_to(expected_root)
        except ValueError:
            return None
        if not script_path.exists() or not script_path.is_file():
            return None
        return script_path

    def _load_readme(self, name: str) -> str:
        meta = self._meta.get(name)
        if not meta:
            return ""
        readme_path = meta.path / "README.md"
        if not readme_path.exists():
            return ""
        try:
            return readme_path.read_text(encoding="utf-8")
        except OSError as exc:
            self.logger.warning("加载 README 失败: %s error=%s", readme_path, exc)
            return ""

    def _load_scripts(self, name: str) -> dict[str, str]:
        meta = self._meta.get(name)
        if not meta:
            return {}
        scripts_dir = meta.path / "scripts"
        if not scripts_dir.exists():
            return {}
        result = {}
        for f in scripts_dir.iterdir():
            if f.suffix == ".py" and f.is_file():
                try:
                    result[f.name] = f.read_text(encoding="utf-8")
                except OSError as exc:
                    self.logger.warning("加载脚本失败: %s error=%s", f, exc)
        return result

    @staticmethod
    def _safe_script_name(name: str) -> str:
        """只允许 .py 结尾的纯文件名，禁止路径字符。"""
        if not name or not name.endswith(".py"):
            return ""
        base = name[:-3]
        if not base or ".." in name or "/" in name or "\\" in name or "|" in name:
            return ""
        return name

    def find_relevant(self, query: str, tokens: list[str], limit: int = 3) -> list[dict[str, Any]]:
        """关键词匹配只用 name + description。"""
        candidates = []
        for meta in self._meta.values():
            haystack = f"{meta.name} {meta.description}"
            score = score_haystack(
                query=query,
                haystack=haystack,
                tokens=tokens,
                title=meta.name,
            )
            if score <= 0:
                continue
            candidates.append(
                (
                    score,
                    {
                        "name": meta.name,
                        "description": meta.description,
                    },
                )
            )
        candidates.sort(key=lambda item: -item[0])
        selected = [item[1] for item in candidates[:limit]]
        self.logger.info("Skill 检索: query=%s result_count=%s", query[:80], len(selected))
        if selected:
            self.logger.info("Skill 检索结果: names=%s", [s["name"] for s in selected])
        return selected

    def list_all(self) -> list[dict[str, str]]:
        """返回所有 skill 的 name + description。"""
        return [
            {"name": m.name, "description": m.description}
            for m in self._meta.values()
        ]

    def delete(self, name: str) -> bool:
        """删除 skill 目录及其所有内容。"""
        meta = self._meta.get(name)
        if meta is None:
            return False
        import shutil

        shutil.rmtree(meta.path, ignore_errors=True)
        del self._meta[name]
        self.logger.info("Skill 已删除: name=%s", name)
        return True

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        """原子写文件：先写临时文件再重命名，防止写一半。"""
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
