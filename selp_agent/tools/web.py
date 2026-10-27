"""Webpage text, image references, and actionable fetch errors."""

from __future__ import annotations

import asyncio
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import html2text
import httpx

from ..logging_utils import get_logger
from .base import ToolDef, ToolRegistry, ToolResult


MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 40_000
MAX_IMAGES = 100
MAX_ATTEMPTS = 3
FETCH_DEADLINE = 60
RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
RETRY_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError)
logger = get_logger("selp_agent.tools.web")


def _srcset_urls(value: str):
    # Commas may be part of URLs; consume width/density descriptors separately.
    remaining = value.strip()
    while remaining:
        remaining = remaining.lstrip(" ,\t\r\n")
        if not remaining:
            break
        pieces = remaining.split(None, 1)
        candidate = pieces[0]
        remaining = pieces[1] if len(pieces) > 1 else ""
        yield candidate.rstrip(",")
        if not candidate.endswith(","):
            remaining = remaining.partition(",")[2]


class _PageImages(HTMLParser):
    def __init__(self, page_url: str):
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.base_url: str | None = None
        self.picture_depth = 0
        self.candidates: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        attrs = dict(attributes)
        if tag == "picture":
            self.picture_depth += 1
        if tag == "base" and self.base_url is None and attrs.get("href"):
            try:
                base = urljoin(self.page_url, attrs["href"].strip())
                if urlsplit(base).scheme in {"http", "https"}:
                    self.base_url = base
            except ValueError:
                pass
        if tag == "img" or tag == "source" and (self.picture_depth or (attrs.get("type") or "").startswith("image/")):
            alt = (attrs.get("alt") or attrs.get("title") or "").strip()[:200]
            for key in ("data-src", "data-original", "data-lazy-src", "src"):
                if attrs.get(key):
                    self.candidates.append((attrs[key], alt))
            for key in ("data-srcset", "srcset"):
                for url in _srcset_urls(attrs.get(key) or ""):
                    self.candidates.append((url, alt))
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}:
                if attrs.get("content"):
                    self.candidates.append((attrs["content"], "页面封面"))

    def handle_endtag(self, tag: str) -> None:
        if tag == "picture":
            self.picture_depth = max(0, self.picture_depth - 1)

    def images(self) -> list[dict[str, str]]:
        images: dict[str, dict[str, str]] = {}
        for candidate, alt in self.candidates:
            candidate = candidate.strip()
            if not candidate or candidate.startswith("#"):
                continue
            try:
                url = urljoin(self.base_url or self.page_url, candidate)
                parsed = urlsplit(url)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    continue
            except ValueError:
                continue
            if url not in images:
                images[url] = {"url": url, "alt": alt}
            elif not images[url]["alt"]:
                images[url]["alt"] = alt
        return list(images.values())


def _strip_html(html: str) -> str:
    parser = html2text.HTML2Text()
    parser.ignore_links = True
    parser.ignore_images = True  # Image references are returned separately.
    parser.ignore_emphasis = True
    parser.body_width = 0
    return "\n".join(line.rstrip() for line in parser.handle(html).splitlines() if line.strip())


def _decode_response(response: httpx.Response) -> str:
    encodings = []
    charset = re.search(r"charset\s*=\s*[\"']?([^\s;\"']+)", response.headers.get("content-type", ""), re.I)
    if charset:
        encodings.append(charset[1])
    declaration = re.search(rb"(?:charset\s*=\s*[\"']?\s*|encoding\s*=\s*[\"'])([\w.-]+)", response.content[:8192], re.I)
    if declaration:
        encodings.append(declaration[1].decode("ascii"))
    for encoding in [*encodings, "utf-8-sig", "gb18030"]:
        try:
            return response.content.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            pass
    return response.content.decode("utf-8", errors="replace")


def _structured_result(data: dict, *, status: str = "ok") -> ToolResult:
    # Both the model-visible result and persisted payload use the same fields.
    return ToolResult(json.dumps(data, ensure_ascii=False, indent=2), status=status, data=data)


def _render_response(response: httpx.Response, raw_html: bool) -> ToolResult:
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    text = _decode_response(response)
    is_html = content_type in {"text/html", "application/xhtml+xml"} or not content_type and bool(
        re.search(r"<!doctype\s+html|<html\b|<head\b|<body\b|<img\b", text[:2048], re.I)
    )
    images = []
    if is_html:
        parser = _PageImages(str(response.url))
        parser.feed(text)
        parser.close()
        images = parser.images()
        if not raw_html:
            text = _strip_html(text)
    truncated = len(text) > MAX_TEXT_CHARS
    if truncated:
        text = text[:MAX_TEXT_CHARS]
    return _structured_result({
        "url": str(response.url), "status_code": response.status_code,
        "format": "html" if raw_html and is_html else "markdown" if is_html else "text",
        "images": images[:MAX_IMAGES], "image_count": len(images),
        "images_truncated": len(images) > MAX_IMAGES, "truncated": truncated,
        "content": text,
    })


def _fetch_error(error: Exception, url: str, attempts: int) -> ToolResult:
    code = type(error).__name__
    detail = str(error).strip() or "未提供额外错误信息"
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        code = f"HTTP_{status}"
        url = str(error.response.url)
        detail = {
            401: "接口要求认证；请使用已授权的访问方式，或切换到已登录的浏览器。",
            403: "网站拒绝访问，可能有反爬或权限限制；请使用浏览器查看，勿反复请求同一地址。",
            404: "地址不存在；先用浏览器打开网站或搜索确认真实地址，不要原样重试。",
            429: "请求受到限流；请稍后再试。",
        }.get(status, f"服务器返回 HTTP {status}；请稍后重试，或使用浏览器查看。")
    elif isinstance(error, httpx.ConnectTimeout):
        detail = "建立连接超时；请检查目标站点、网络或代理。"
    elif isinstance(error, httpx.ReadTimeout):
        detail = "等待响应数据超时；站点可能响应缓慢，请稍后重试或使用浏览器。"
    elif isinstance(error, TimeoutError):
        detail = f"抓取总耗时达到 {FETCH_DEADLINE} 秒；请稍后重试或使用浏览器。"
    elif isinstance(error, httpx.ProxyError):
        detail = f"代理连接失败：{detail}。请检查代理配置。"
    elif isinstance(error, httpx.NetworkError):
        detail = f"网络连接或传输失败：{detail}。请检查网络、代理或证书配置。"
    logger.warning("web_fetch failed: code=%s attempts=%s", code, attempts)
    return _structured_result({
        "url": url, "status_code": error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None,
        "content": "", "images": [], "code": code, "error": detail, "attempts": attempts,
    }, status="error")


async def _web_fetch(url: str, raw_html: bool = False) -> ToolResult:
    attempts = 0
    try:
        parsed = httpx.URL(url)
        if parsed.scheme not in {"http", "https"} or not parsed.host:
            raise ValueError("只支持完整的 HTTP 或 HTTPS 网页地址")
        async with asyncio.timeout(FETCH_DEADLINE), httpx.AsyncClient(
            timeout=httpx.Timeout(30, connect=10), follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; SelpAgent/0.1)",
                     "Accept": "text/html,application/xhtml+xml,application/xml,application/json,text/plain;q=0.9,*/*;q=0.5",
                     "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        ) as client:
            for attempt in range(MAX_ATTEMPTS):
                attempts = attempt + 1
                try:
                    async with client.stream("GET", url) as response:
                        response.raise_for_status()
                        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        if content_type and not (content_type.startswith("text/") or "json" in content_type or "xml" in content_type
                                                 or content_type == "application/javascript"):
                            return _structured_result({
                                "url": str(response.url), "status_code": response.status_code,
                                "content": "", "images": [], "code": "UNSUPPORTED_CONTENT_TYPE",
                                "error": f"该地址返回 {content_type}，不是网页文本。请使用浏览器查看或下载文件。",
                                "content_type": content_type, "attempts": attempts,
                            }, status="error")
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > MAX_RESPONSE_BYTES:
                                raise ValueError("响应正文超过 5 MiB，已停止读取；请使用浏览器或下载文件后分段读取")
                        # Preserve the final URL/headers while providing the bounded, decoded body.
                        downloaded = httpx.Response(response.status_code, headers={"content-type": response.headers.get("content-type", "")},
                                                    content=bytes(body), request=response.request)
                        return _render_response(downloaded, raw_html)
                except (httpx.HTTPStatusError, *RETRY_ERRORS) as error:
                    retryable = isinstance(error, RETRY_ERRORS) or error.response.status_code in RETRY_STATUSES
                    if not retryable or attempts == MAX_ATTEMPTS:
                        raise
                    delay = 0.5 * 2 ** attempt
                    if isinstance(error, httpx.HTTPStatusError):
                        try:
                            delay = min(5.0, max(delay, float(error.response.headers.get("retry-after", "0"))))
                        except ValueError:
                            pass
                    logger.info("web_fetch retry: host=%s type=%s attempt=%s", parsed.host, type(error).__name__, attempts)
                    await asyncio.sleep(delay)
    except Exception as error:
        return _fetch_error(error, url, attempts)


def _web_fetch_sync(url: str, raw_html: bool = False) -> ToolResult:
    return asyncio.run(_web_fetch(url, raw_html=raw_html))


def register_web_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(
        name="web_fetch",
        description="通过 HTTP 抓取网页，返回 JSON：content 为正文，images 为图片列表（每项含绝对地址 url 和说明 alt，不下载图片），并附最终 url、HTTP 状态、format 及截断标记。正文最多 40000 字符，图片最多 100 个。支持文本、JSON、XML；不执行 JavaScript、不共享浏览器登录态。动态页面或 401/403 请使用浏览器；404 请检查地址。临时网络/服务器错误自动有限重试。",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "完整的 HTTP 或 HTTPS 网页地址"},
                "raw_html": {"type": "boolean", "description": "content 字段返回原始 HTML，同时填充 images 列表；默认 false，HTML 正文转为 Markdown。", "default": False},
            },
            "required": ["url"],
        },
        handler=_web_fetch_sync,
    ))
