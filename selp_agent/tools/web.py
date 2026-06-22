"""web: 网络搜索与抓取"""

import html2text
import httpx

from .base import ToolDef, ToolRegistry


def _strip_html(html: str) -> str:
    """去除 HTML 标签，返回纯文本。"""
    h = html2text.HTML2Text()
    h.ignore_links = True
    h.ignore_images = True
    h.ignore_emphasis = True
    h.body_width = 0  # 不自动换行
    text = h.handle(html)
    # 清理多余空行
    lines = [line.rstrip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned


async def _web_fetch(url: str, raw_html: bool = False) -> str:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(url, follow_redirects=True)
            resp.raise_for_status()

            # 处理编码问题
            content_type = resp.headers.get("content-type", "")
            if "charset" in content_type.lower():
                text = resp.text
            else:
                try:
                    text = resp.content.decode("utf-8")
                except UnicodeDecodeError:
                    try:
                        text = resp.content.decode("gbk")
                    except UnicodeDecodeError:
                        text = resp.content.decode("utf-8", errors="replace")

            if raw_html:
                header = f"[{resp.status_code}] {url} (原始 HTML)"
            else:
                text = _strip_html(text)
                header = f"[{resp.status_code}] {url} (Markdown)"

            return f"{header}\n{text}"
    except Exception as e:
        return f"抓取失败: {e}"


def _web_fetch_sync(url: str, raw_html: bool = False) -> str:
    import asyncio
    return asyncio.run(_web_fetch(url, raw_html=raw_html))


def register_web_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(
        name="web_fetch",
        description="抓取网页内容并解析为 Markdown。默认将 HTML 解析为 Markdown 返回，raw_html=true 时返回原始 HTML（仅用于需要分析 CSS/样式时）",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "网页地址"},
                "raw_html": {
                    "type": "boolean",
                    "description": "是否返回原始 HTML（默认 false，返回解析后的 Markdown）",
                    "default": False,
                },
            },
            "required": ["url"],
        },
        handler=_web_fetch_sync,
    ))
