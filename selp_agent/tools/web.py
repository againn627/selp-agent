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
from .status import CODE_OK


MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 40_000
MAX_IMAGES = 100
IMAGE_EXTENSIONS = re.compile(r"\.(?:jpe?g|png|webp|gif|svg|avif|bmp|ico|tiff?)$", re.I)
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


def _image_identity(url: str) -> str:
    """判定两张图是不是同一张。

    图片文件靠路径区分，query 多是宽高、质量、裁切参数，翻页或缩略图会给出同一文件的
    多个尺寸。但只在路径本身是图片文件时才敢忽略 query：像 /_image?href=xxx 这种接口
    形态，query 就是资源标识，忽略会把不同的图合并掉。
    """
    parts = urlsplit(url)
    if IMAGE_EXTENSIONS.search(parts.path):
        return f"{parts.netloc}{parts.path}"
    return url


class _PageImages(HTMLParser):
    """按元素收集图片，每个 img/picture 只算一张。

    <picture> 里的多个 source 和 img 按规范就是同一张图的格式与尺寸变体，浏览器只渲染其中
    一个，这里也只取一个代表（优先 img 的 src，它是兼容性兜底）。og:image 放最后，与正文
    主图重复时自然并进去，不抢占正文的 alt。
    """

    def __init__(self, page_url: str):
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.base_url: str | None = None
        self.picture_depth = 0
        self.groups: list[dict] = []
        self.current: dict | None = None
        self.covers: list[str] = []

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        attrs = dict(attributes)
        if tag == "base" and self.base_url is None and attrs.get("href"):
            try:
                base = urljoin(self.page_url, attrs["href"].strip())
                if urlsplit(base).scheme in {"http", "https"}:
                    self.base_url = base
            except ValueError:
                pass
        if tag == "picture":
            self.picture_depth += 1
            self.current = {"alt": "", "img": [], "sources": []}
            self.groups.append(self.current)
            return
        if tag == "img":
            alt = (attrs.get("alt") or attrs.get("title") or "").strip()[:200]
            group = self.current if self.picture_depth else {"alt": alt, "img": [], "sources": []}
            if not self.picture_depth:
                self.groups.append(group)
            group["alt"] = group["alt"] or alt
            for key in ("data-src", "data-original", "data-lazy-src", "src"):
                if attrs.get(key):
                    group["img"].append(attrs[key])
            for key in ("data-srcset", "srcset"):
                group["img"].extend(_srcset_urls(attrs.get(key) or ""))
            return
        if tag == "source" and (self.picture_depth or (attrs.get("type") or "").startswith("image/")):
            if self.current is not None:
                for key in ("data-srcset", "srcset"):
                    self.current["sources"].extend(_srcset_urls(attrs.get(key) or ""))
                for key in ("data-src", "src"):
                    if attrs.get(key):
                        self.current["sources"].append(attrs[key])
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}:
                if attrs.get("content"):
                    self.covers.append(attrs["content"])

    def handle_endtag(self, tag: str) -> None:
        if tag == "picture":
            self.picture_depth = max(0, self.picture_depth - 1)
            self.current = None

    def _absolute(self, candidate: str) -> str | None:
        candidate = candidate.strip()
        if not candidate or candidate.startswith("#"):
            return None
        try:
            url = urljoin(self.base_url or self.page_url, candidate)
            parsed = urlsplit(url)
        except ValueError:
            return None
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None
        return url

    def images(self) -> list[dict[str, str]]:
        ordered: list[tuple[str, str]] = []
        for group in self.groups:
            for candidate in [*group["img"], *group["sources"]]:
                url = self._absolute(candidate)
                if url:
                    ordered.append((url, group["alt"]))
                    break
        for candidate in self.covers:
            url = self._absolute(candidate)
            if url:
                ordered.append((url, "页面封面"))
        images: dict[str, dict[str, str]] = {}
        for url, alt in ordered:
            key = _image_identity(url)
            if key in images:
                if alt and not images[key]["alt"]:
                    images[key]["alt"] = alt
                continue
            images[key] = {"url": url, "alt": alt}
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


def _structured_result(data: dict, *, code: str = CODE_OK) -> ToolResult:
    # 正文就是 JSON；code 只在正文里出现一次，不再另存副本。
    text = json.dumps({**data, "code": code} if code != CODE_OK else data, ensure_ascii=False, indent=2)
    return ToolResult(text, code=code)


def _same_url(left, right) -> bool:
    """判断请求地址与最终地址是否指向同一资源，忽略大小写、默认端口和空路径差异。"""
    try:
        a, b = httpx.URL(left), httpx.URL(right)
    except (TypeError, ValueError):
        return False
    return (
        a.scheme == b.scheme
        and a.host == b.host
        and (a.port or (443 if a.scheme == "https" else 80)) == (b.port or (443 if b.scheme == "https" else 80))
        and (a.path or "/") == (b.path or "/")
        and a.query == b.query
    )


def _render_response(response: httpx.Response, raw_html: bool, requested_url: str) -> ToolResult:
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
    # 默认值不占字段：只有跳转到别的地址、非 Markdown 输出、被截断时才额外说明。
    data: dict = {}
    if not _same_url(requested_url, response.url):
        data["url"] = str(response.url)
    output_format = "html" if raw_html and is_html else "markdown" if is_html else "text"
    if output_format != "markdown":
        data["format"] = output_format
    if images:
        data["images"] = images[:MAX_IMAGES]
        if len(images) > MAX_IMAGES:
            data["images_total"] = len(images)
    if truncated:
        data["truncated"] = True
    data["content"] = text
    return _structured_result(data)


def _root_cause(error: BaseException) -> str:
    """沿异常链找第一条非空说明。httpx 的流式请求常在最外层给出空字符串。"""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message = str(current).strip()
        if message:
            return message
        current = current.__cause__ or current.__context__
    return ""


def _fetch_error(error: Exception, url: str, attempts: int) -> ToolResult:
    code = type(error).__name__
    detail = str(error).strip() or _root_cause(error) or "未提供额外错误信息"
    final_url = None
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        code = f"HTTP_{status}"
        final_url = str(error.response.url)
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
    if attempts > 1:
        detail = f"{detail}（已尝试 {attempts} 次）"
    logger.warning("web_fetch failed: code=%s attempts=%s", code, attempts)
    data: dict = {}
    if final_url and not _same_url(url, final_url):
        data["url"] = final_url
    data["error"] = detail
    return _structured_result(data, code=code)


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
                            data: dict = {}
                            if not _same_url(url, response.url):
                                data["url"] = str(response.url)
                            data["error"] = f"该地址返回 {content_type}，不是网页文本。请使用浏览器查看或下载文件。"
                            return _structured_result(data, code="UNSUPPORTED_CONTENT_TYPE")
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > MAX_RESPONSE_BYTES:
                                raise ValueError("响应正文超过 5 MiB，已停止读取；请使用浏览器或下载文件后分段读取")
                        # Preserve the final URL/headers while providing the bounded, decoded body.
                        downloaded = httpx.Response(response.status_code, headers={"content-type": response.headers.get("content-type", "")},
                                                    content=bytes(body), request=response.request)
                        return _render_response(downloaded, raw_html, url)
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
        description="通过 HTTP 抓取网页，返回 JSON：content 为正文（HTML 转 Markdown），images 为页面图片列表（每项含绝对地址 url 和说明 alt，同一张图的不同尺寸只保留一条，不下载图片）。仅在发生跳转时给 url（真实地址），非 Markdown 时给 format，被截断时给 truncated，图片超过 100 张时给 images_total。正文最多 40000 字符。支持文本、JSON、XML；不执行 JavaScript、不共享浏览器登录态。动态页面或 401/403 请使用浏览器；404 请检查地址。临时网络/服务器错误自动有限重试。",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "完整的 HTTP 或 HTTPS 网页地址"},
                "raw_html": {"type": "boolean", "description": "content 字段返回原始 HTML，同时填充 images 列表；默认 false，HTML 正文转为 Markdown。", "default": False},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        handler=_web_fetch_sync,
    ))
