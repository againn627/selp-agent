"""Skill 管理工具。"""

from __future__ import annotations

import json

from ..config import resolve_project_path
from .base import ToolDef, ToolRegistry, ToolResult


def register_skill_tools(registry: ToolRegistry, memory_manager) -> None:
    def install_skill(source_dir: str, overwrite: bool = False, context=None) -> str | ToolResult:
        try:
            source = resolve_project_path(source_dir, (context or {}).get("project"))
            result = memory_manager.skill_store.install(str(source), overwrite=overwrite)
        except Exception as exc:
            return ToolResult.error(f"Skill 安装失败: {exc}")
        state = "已启用" if result["enabled"] else "保持禁用"
        return f'Skill "{result["name"]}" 已安装，{state}。目录: {result["path"]}'

    def read_skill(skill_name: str) -> str | ToolResult:
        skill = memory_manager.skill_store.get_by_name(skill_name)
        if not skill:
            return ToolResult.error(f"未找到 Skill: {skill_name}")
        return json.dumps(skill, ensure_ascii=False, indent=2)

    registry.register(ToolDef(
        name="install_skill",
        description=(
            "校验并安装本地 Skill 目录。安装前读取内置 skill 文档。"
            "已安装目录就地校验，保留启用状态。局部修改直接用 edit_file，无需重装。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "source_dir": {"type": "string", "minLength": 1, "description": "直接包含 SKILL.md 的目录"},
                "overwrite": {
                    "type": "boolean", "default": False,
                    "description": "仅在用户明确要求整包替换同名 Skill 时开启，旧目录中未提供的文件将被移除",
                },
            },
            "required": ["source_dir"],
            "additionalProperties": False,
        },
        handler=install_skill,
    ))

    registry.register(ToolDef(
        name="read_skill",
        description=(
            "读取指定 Skill 的完整 SKILL.md 和元数据，用于执行或修改前了解流程。"
            "path 为 Skill 目录的绝对路径，修改前核对名称，用 edit_file 局部编辑。"
        ),
        parameters={
            "type": "object",
            "properties": {"skill_name": {"type": "string"}},
            "required": ["skill_name"],
            "additionalProperties": False,
        },
        handler=read_skill,
    ))
