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
            "根据当前对话创建或更新一个个人 Skill，并校验 SKILL.md 格式。"
            "skill_md 必须包含标准 YAML frontmatter。只覆盖 SKILL.md 和 files 中列出的文件，"
            "其它已有文件（如 scripts/）会保留，不会清空；不传 files 表示只改 SKILL.md。"
            "脚本较多时不必把内容塞进 files：先用 read_skill 拿到 skill 目录路径，"
            "再用 write_file/edit_file 直接写入该目录即可。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "skill_md": {"type": "string", "description": "完整 SKILL.md 内容"},
                "files": {"type": "object", "description": "本次要新增或更新的文件，键为相对 Skill 根目录的路径，值为文件内容；未列出的已有文件保持不变"},
            },
            "required": ["skill_md"],
            "additionalProperties": False,
        },
        handler=save_as_skill,
    ))

    registry.register(ToolDef(
        name="read_skill",
        description=(
            "读取指定 Skill 的完整 SKILL.md 和元数据，用于执行或修改前了解流程。"
            "返回 path 是该 Skill 目录的绝对路径，可用 write_file/edit_file/list_files "
            "直接增删改其中的脚本文件。"
        ),
        parameters={
            "type": "object",
            "properties": {"skill_name": {"type": "string"}},
            "required": ["skill_name"],
            "additionalProperties": False,
        },
        handler=read_skill,
    ))
