"""Exact text replacements shared by file and memory tools."""

TEXT_EDITS_SCHEMA = {
    "type": "array",
    "minItems": 1,
    "description": "按顺序执行的正文片段替换；每个 old_string 必须非空且唯一匹配，new_string 为空表示删除。",
    "items": {
        "type": "object",
        "properties": {
            "old_string": {"type": "string", "minLength": 1},
            "new_string": {"type": "string"},
        },
        "required": ["old_string", "new_string"],
        "additionalProperties": False,
    },
}


def replace_text(content: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
    if not old_string:
        raise ValueError("old_string 不能为空；初始化请提供完整内容")
    matches = content.count(old_string)
    if not matches:
        raise ValueError(f"未找到要替换的文本:\n{old_string}")
    if matches > 1 and not replace_all:
        raise ValueError(f"找到 {matches} 处匹配，请提供更多上下文使 old_string 唯一")
    return content.replace(old_string, new_string, -1 if replace_all else 1)


def apply_text_edits(content: str, edits: list[dict[str, str]]) -> str:
    if not edits:
        raise ValueError("edits 不能为空")
    for edit in edits:
        content = replace_text(content, edit["old_string"], edit["new_string"])
    return content
