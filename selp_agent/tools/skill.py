"""Skill 管理工具。"""

from __future__ import annotations

import json

from .base import ToolDef, ToolRegistry, ToolResult


def register_skill_tools(registry: ToolRegistry, memory_manager) -> None:
    def install_skill(source_dir: str) -> str | ToolResult:
        try:
            result = memory_manager.skill_store.install(source_dir)
        except Exception as exc:
            return ToolResult.error(f"Skill 安装失败: {exc}")
        return f'Skill "{result["name"]}" 已安装，后续上下文将包含它。'

    def save_as_skill(skill_md: str, files: dict[str, str] | None = None) -> str | ToolResult:
        try:
            result = memory_manager.skill_store.save(skill_md, files or {})
        except Exception as exc:
            return ToolResult.error(f"Skill 保存失败: {exc}")
        return f'Skill "{result["name"]}" 已保存，后续上下文将包含它。'

    def read_skill(skill_name: str) -> str | ToolResult:
        skill = memory_manager.skill_store.get_by_name(skill_name)
        if not skill:
            return ToolResult.error(f"未找到 Skill: {skill_name}")
        return json.dumps(skill, ensure_ascii=False, indent=2)

    registry.register(ToolDef(
        name="install_skill",
        description=(
            "安装一个已经下载到本地的 Skill 目录。"
            "source_dir 必须直接包含标准 SKILL.md；下载、解压和准备目录请先使用通用工具完成。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "source_dir": {"type": "string", "description": "已准备好的本地 Skill 目录"},
            },
            "required": ["source_dir"],
            "additionalProperties": False,
        },
        handler=install_skill,
    ))

    registry.register(ToolDef(
        name="save_as_skill",
        description=(
            "根据当前对话创建或覆盖一个个人 Skill。skill_md 必须包含标准 YAML frontmatter，"
            "files 可选，用于保存 scripts/、references/ 或 assets/ 下的文件。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "skill_md": {"type": "string", "description": "完整 SKILL.md 内容"},
                "files": {"type": "object", "description": "相对 Skill 根目录的附加文件内容"},
            },
            "required": ["skill_md"],
            "additionalProperties": False,
        },
        handler=save_as_skill,
    ))

    registry.register(ToolDef(
        name="read_skill",
        description="读取指定 Skill 的完整 SKILL.md 和元数据，用于执行或修改前了解流程。",
        parameters={
            "type": "object",
            "properties": {"skill_name": {"type": "string"}},
            "required": ["skill_name"],
            "additionalProperties": False,
        },
        handler=read_skill,
    ))
