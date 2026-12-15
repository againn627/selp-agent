"""按名称读取随程序发布的操作说明。"""

from pathlib import Path

from ..config import SKILLS_DIR
from .base import ToolDef, ToolRegistry, ToolResult


_DOCS_DIR = Path(__file__).resolve().parents[1] / "resources" / "docs"
BUILTIN_DOCS = {"skill": "skill.md"}


def read_builtin_doc(name: str) -> str | ToolResult:
    filename = BUILTIN_DOCS.get(name)
    if not filename:
        return ToolResult.error(f"未知内置文档: {name}", "INVALID_ARGUMENT")
    try:
        text = (_DOCS_DIR / filename).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return ToolResult.error(f"读取内置文档 {name} 失败: {exc}")
    return text.replace("{{SKILLS_DIR}}", SKILLS_DIR.as_posix())


def register_builtin_doc_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(
        name="read_builtin_doc",
        description="按名称读取内置操作说明。创建、修改或安装 Skill 前读取 skill。",
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string", "enum": list(BUILTIN_DOCS)}},
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=read_builtin_doc,
    ))
