"""Text replacements and change statistics shared by file tools and records."""

import difflib
import re

# Bound character matching after equal edges have been removed. Large spans
# still receive line diffs; their character counts are explicitly unavailable.
_MAX_CHARACTER_MATCH_PAIRS = 1_000_000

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


def _character_changes(old: str, new: str) -> tuple[int, int] | None:
    # Trim equal edges before character matching, especially on long lines.
    start, end = 0, min(len(old), len(new))
    while start < end and old[start] == new[start]:
        start += 1
    old_end, new_end = len(old), len(new)
    while old_end > start and new_end > start and old[old_end - 1] == new[new_end - 1]:
        old_end -= 1
        new_end -= 1
    old, new = old[start:old_end], new[start:new_end]
    if not old or not new:
        return len(new), len(old)
    if len(old) * len(new) > _MAX_CHARACTER_MATCH_PAIRS:
        return None
    added = deleted = 0
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            added += d - c
            deleted += b - a
    return added, deleted


def _range(start: int, stop: int) -> str:
    length = stop - start
    return str(start + 1) if length == 1 else f"{start if length == 0 else start + 1},{length}"


def compare_text(old: str, new: str, filename: str | None = None) -> dict:
    """Compare content with LF/CRLF treated equally; report format changes separately.

    Character counts include whitespace and count each logical newline as one
    character. Supplying a filename also generates a unified diff using the same
    alignment as the statistics, avoiding difflib's popular-line heuristic.
    """
    old_lines = old.replace("\r\n", "\n").replace("\r", "\n").splitlines(keepends=True)
    new_lines = new.replace("\r\n", "\n").replace("\r", "\n").splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    result = {"added": 0, "deleted": 0, "added_chars": 0, "deleted_chars": 0, "note": ""}
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag != "equal":
            result["added"] += d - c
            result["deleted"] += b - a
            if result["added_chars"] is not None:
                counts = _character_changes("".join(old_lines[a:b]), "".join(new_lines[c:d]))
                if counts is None:
                    result["added_chars"] = result["deleted_chars"] = None
                else:
                    added, deleted = counts
                    result["added_chars"] += added
                    result["deleted_chars"] += deleted

    def endings(text: str) -> str:
        labels = {"\n": "LF", "\r\n": "CRLF", "\r": "CR"}
        return "/".join(labels[item] for item in sorted(set(re.findall(r"\r\n|\r|\n", text))))

    old_style, new_style = endings(old), endings(new)
    if old != new and old_lines == new_lines:
        detail = f"{old_style} → {new_style}" if old_style != new_style else f"{old_style} 的分布变化"
        result["note"] = f"仅换行格式变化：{detail}（字符统计不计换行编码差异）"
    elif old_style and new_style and old_style != new_style:
        result["note"] = f"换行格式变化：{old_style} → {new_style}（字符统计不计换行编码差异）"
    if result["added_chars"] is None:
        result["note"] = "；".join(filter(None, [result["note"], "字符比较范围超出上限，未统计字符数"]))
    if filename is not None:
        patch: list[str] = []
        for group in matcher.get_grouped_opcodes(3):
            if not patch:
                patch.extend([f"--- a/{filename}\n", f"+++ b/{filename}\n"])
            patch.append(f"@@ -{_range(group[0][1], group[-1][2])} +{_range(group[0][3], group[-1][4])} @@\n")
            for tag, a, b, c, d in group:
                segments = [(" ", old_lines[a:b])] if tag == "equal" else []
                if tag in {"replace", "delete"}:
                    segments.append(("-", old_lines[a:b]))
                if tag in {"replace", "insert"}:
                    segments.append(("+", new_lines[c:d]))
                for prefix, lines in segments:
                    for line in lines:
                        patch.append(prefix + line)
                        if not line.endswith("\n"):
                            patch.append("\n\\ No newline at end of file\n")
        result["diff"] = "".join(patch)
    return result
