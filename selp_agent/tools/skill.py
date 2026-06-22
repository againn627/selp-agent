"""Skill 工具：保存、查询、读取、执行。"""

from __future__ import annotations

from .base import ToolDef, ToolRegistry


def register_skill_tools(registry: ToolRegistry, memory_manager) -> None:
    def save_as_skill(
        skill_name: str,
        description: str,
        readme: str,
        scripts: dict[str, str] | None = None,
        old_skill_name: str = "",
    ) -> str:
        if not skill_name.strip():
            return "skill_name 不能为空"
        memory_manager.skill_store.upsert(
            name=skill_name.strip(),
            description=description.strip(),
            readme=readme,
            scripts=scripts or {},
            old_name=old_skill_name.strip() if old_skill_name else "",
        )
        action = "更新" if old_skill_name else "保存"
        return f'Skill "{skill_name}" 已{action}。'

    def get_skill_info(skill_name: str) -> str:
        skill = memory_manager.skill_store.get_by_name(skill_name)
        if not skill:
            return f"未找到 skill: {skill_name}"
        import json

        return json.dumps(
            {
                "skill_name": skill["name"],
                "description": skill["description"],
                "readme": skill["readme"],
                "scripts": skill["scripts"],
            },
            ensure_ascii=False,
            indent=2,
        )

    def read_skill_readme(skill_name: str) -> str:
        content = memory_manager.skill_store.get_readme(skill_name)
        if content == "":
            return f"未找到 skill 或 README 为空: {skill_name}"
        return content

    def run_skill_script(
        skill_name: str,
        script_name: str,
        args: dict | None = None,
    ) -> str:
        return memory_manager.run_skill_script(
            skill_name=skill_name,
            script_name=script_name,
            args=args or {},
        )

    registry.register(
        ToolDef(
            name="save_as_skill",
            description=(
                "保存或更新 skill。"
                "适用于用户要求'记住这个流程''保存为 skill''以后按这个做'等场景。"
                "\n规则："
                "\n- 新增时 old_skill_name 留空"
                "\n- 修改时 old_skill_name 传原名称，skill_name 可传新名称或原名称"
                "\n- scripts 中的 key 为文件名（如 fetch_weather.py），value 为完整 Python 代码"
                "\n- 脚本通过 os.environ.get('SELP_SCRIPT_ARGS') 读取参数（JSON 字符串）"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "skill_name": {"type": "string"},
                    "old_skill_name": {
                        "type": "string",
                        "description": "原 skill 名称，修改时必填，新增时留空",
                    },
                    "description": {"type": "string"},
                    "readme": {
                        "type": "string",
                        "description": "Markdown 格式文档，说明功能、脚本列表、参数、执行流程",
                    },
                    "scripts": {
                        "type": "object",
                        "description": "脚本字典，key 为 .py 文件名，value 为 Python 代码",
                    },
                },
                "required": ["skill_name", "description", "readme"],
            },
            handler=save_as_skill,
        )
    )

    registry.register(
        ToolDef(
            name="get_skill_info",
            description="获取 skill 的完整信息（skill.json + README.md + scripts），用于修改前查看",
            parameters={
                "type": "object",
                "properties": {
                    "skill_name": {"type": "string"},
                },
                "required": ["skill_name"],
            },
            handler=get_skill_info,
        )
    )

    registry.register(
        ToolDef(
            name="read_skill_readme",
            description="读取指定 skill 的 README.md，用于执行时理解流程",
            parameters={
                "type": "object",
                "properties": {
                    "skill_name": {"type": "string"},
                },
                "required": ["skill_name"],
            },
            handler=read_skill_readme,
        )
    )

    registry.register(
        ToolDef(
            name="run_skill_script",
            description=(
                "执行指定 skill 的 Python 脚本。"
                "执行前请先 read_skill_readme 了解流程和参数。"
                "\n规则："
                "\n- 参数通过 args dict 传入，后端以 JSON 环境变量 SELP_SCRIPT_ARGS 传给脚本"
                "\n- 脚本必须用 print() 输出结果，模型通过返回值读取"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "skill_name": {"type": "string"},
                    "script_name": {
                        "type": "string",
                        "description": "scripts 目录下的 .py 文件名",
                    },
                    "args": {
                        "type": "object",
                        "description": "脚本参数字典，如 {\"city\": \"上海\"}",
                    },
                },
                "required": ["skill_name", "script_name"],
            },
            handler=run_skill_script,
        )
    )
