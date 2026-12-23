"""把用户消息中的引用标签展开为模型可读的原文或定位提示。"""

from ..attachments import store_quote
from ..logging_utils import get_logger


def _source(quote: dict) -> str:
    path = quote.get("target_path")
    if not path:
        return "引用会话消息"
    label = f"引用文件：{path}"
    start, end = quote.get("start_line"), quote.get("end_line")
    if start and end:
        label += f" 第{start}行" if start == end else f" 第{start}-{end}行"
        if quote.get("start_column") and quote.get("end_column"):
            label += f"（起始列{quote['start_column']}，结束列{quote['end_column']}）"
    return label


def _in_context(text: str, messages: list[dict]) -> bool:
    # 只认实际提供给模型的对话正文。附件路径、工具输出和仅存在于数据库的消息不算。
    for message in reversed(messages):
        if message.get("kind", message.get("role")) not in ("user", "assistant", "supplement"):
            continue
        body = message.get("content") or ""
        if isinstance(body, list):
            body = body[0].get("text", "") if body else ""
        if text in body:
            return True
    return False


def _fragment(quote: dict, messages: list[dict]) -> str:
    text = quote["selected_text"]
    label = f"【{_source(quote)}】"
    if len(text) <= 500:
        return f"{label}「{text}」"
    preview = f"{text[:50]}……（省略{len(text) - 100}个字符）……{text[-50:]}"
    result = f"{label}「{preview}」"
    if quote.get("target_path") or _in_context(text, messages):
        return result
    try:
        return f"{result}（完整引用内容见附件：{store_quote(text)}）"
    except OSError:
        get_logger(__name__).warning("引用附件保存失败，改用完整原文", exc_info=True)
        return f"{label}「{text}」"


def render_quotes(text: str, quotes: list[dict] | None, messages: list[dict]) -> str:
    if not quotes:
        return text
    parts = []
    cursor = 0
    for quote in quotes:
        start, end = quote.get("offset"), quote.get("end")
        if not isinstance(start, int) or not isinstance(end, int) or not cursor <= start < end <= len(text):
            continue
        parts.extend((text[cursor:start], _fragment(quote, messages)))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def render_quote_rows(rows: list[dict]) -> list[dict]:
    """在模型副本上展开，压缩移走原消息后，下次构建会重新判断是否需要附件。"""
    result = []
    for row in rows:
        if row.get("quotes"):
            content = render_quotes(row["content"], row["quotes"], result)
            row = {**row, "content": content}
        result.append(row)
    return result
