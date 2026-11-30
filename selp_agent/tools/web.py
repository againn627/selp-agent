"""Webpage text, image references, and actionable fetch errors."""

from __future__ import annotations

import asyncio
import json
import re
from html import escape as _html_escape

# 图标链接（<a><svg/></a>）在图片被忽略后会变成 [](url)，是纯噪音。
EMPTY_MARKDOWN_LINK = re.compile(r"\[\s*\]\([^)\s]*\)")
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import html2text
import httpx

from ..logging_utils import get_logger
from .base import ToolDef, ToolRegistry, ToolResult
from .status import CODE_OK


MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 40_000
MAX_IMAGES = 10
IMAGE_EXTENSIONS = re.compile(r"\.(?:jpe?g|png|webp|gif|svg|avif|bmp|ico|tiff?)$", re.I)
MAX_ATTEMPTS = 3
FETCH_DEADLINE = 60
RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
RETRY_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError)
logger = get_logger("selp_agent.tools.web")

# --- 正文去噪（借鉴 Firecrawl onlyMainContent，零第三方依赖） ---
# 这些标签本身几乎从不承载正文，整块丢弃。语义噪音标签（nav/header/footer/aside）
# 也在这里，但受白名单保护（见 _Element.contains_main）。
NOISE_TAGS = frozenset({
    "script", "style", "noscript", "head", "template", "svg",
    "iframe", "canvas", "nav", "header", "footer", "aside",
})
# class/id 噪音判定词表（对齐 Firecrawl selector 清单），分三层避免误伤：
# 1) 强词：连字符分量命中即删（sidebar-nav、advertisement-block）。
# 2) 精确词：仅完整 token 命中才删（cookie、social、navigation）。
#    这样 navigation-guide / cookie-recipe 这类可能是正文的 class 不会被误杀。
# 3) 组合词：弱词本身不删，但和“伙伴词”一起出现时删（cookie-banner、
#    related-posts、social-links）。
NOISE_ATTR_STRONG = frozenset({
    "navbar", "sidebar", "aside", "modal",
    "popup", "overlay", "advert", "advertisement", "grecaptcha",
    "breadcrumbs", "breadcrumb", "lang-selector", "language-selector",
})
# header/footer 特殊：作为分量且不是 token 首段时（asset-header、entry-header）
# 是“文章头部/尾部”，属于正文，不能删；仅完整 token 或作为首段（header-nav）才删。
NOISE_ATTR_LEADING = frozenset({"header", "footer"})
NOISE_ATTR_EXACT = frozenset({
    "ad", "ads", "nav", "menu", "widget", "share", "banner",
    "top", "bottom", "side", "cookie", "social", "language",
    "navigation", "comment", "comments", "related", "recommend",
    "recommended", "recommendation", "grecaptcha-badge",
})
NOISE_COMPANIONS = frozenset({
    "banner", "posts", "post", "links", "list", "items", "bar",
    "selector", "media", "buttons", "icons", "wrapper", "container",
})
# 白名单：块内含这些标记时视为正文容器，即使命中噪音也不删（对齐 Firecrawl
# FORCE_INCLUDE_MAIN_TAGS 的防误伤思路）。
MAIN_ATTR_TOKENS = frozenset({
    "main", "main-content", "article-body", "article-content",
    "post-content", "entry-content",
})
VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})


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


class _Element:
    """正文去噪用的最小 DOM 节点。只保留序列化所需的字段。"""
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "_Element | None"):
        self.tag = tag
        self.attrs = attrs
        self.children: list["_Element | str"] = []
        self.parent = parent

    def attr_tokens(self, name: str) -> set[str]:
        """把 class/id 拆成小写 token 集合，兼容空格与常见分隔符。"""
        raw = self.attrs.get(name, "")
        return {t for t in re.split(r"[\s]+", raw.strip().lower()) if t}

    def noise_match(self) -> bool:
        """强词看分量、精确词看完整 token、header/footer 看首段、弱词看组合。"""
        full: set[str] = set()
        parts: set[str] = set()
        leading: set[str] = set()  # 每个连字符 token 的首段
        for attr in ("class", "id"):
            for token in self.attr_tokens(attr):
                full.add(token)
                segments = [p for p in re.split(r"[_\-]", token) if p]
                parts.update(segments)
                if segments:
                    leading.add(segments[0])
        if parts & NOISE_ATTR_STRONG or full & NOISE_ATTR_STRONG:
            return True
        if full & NOISE_ATTR_EXACT:
            # 完整 class token 就是噪音词（class="cookie" / class="ad ads"）。
            return True
        # header/footer：完整 token，或作为组合 token 的首段才算噪音；
        # 作为后缀（asset-header / entry-footer）是文章头尾，保留。
        if full & NOISE_ATTR_LEADING or leading & NOISE_ATTR_LEADING:
            return True
        # 组合：含精确词分量，且同时含一个伙伴分量（cookie-banner / related-posts），
        # 或含两个精确词分量（nav-menu / comment-list）。
        exact_parts = parts & NOISE_ATTR_EXACT
        if exact_parts and parts & NOISE_COMPANIONS:
            return True
        if len(exact_parts) >= 2:
            return True
        return False

    def is_noise(self) -> bool:
        # 所有噪音判定（语义标签、class/id 关键词、ARIA 地标）统一受白名单保护：
        # 块内若含正文容器标记则不删。这对齐 Firecrawl 把 FORCE_INCLUDE_MAIN_TAGS
        # 应用于全部 EXCLUDE selector 的做法，避免误删正文。
        role = self.attrs.get("role", "").strip().lower()
        tag_noise = self.tag in NOISE_TAGS
        # 位于 main/article 内的语义块多为章节结构与标题，是正文的一部分，保留；
        # 页面级（body 直属）的 header/nav/footer/aside 才当作噪音删。
        if tag_noise and self._inside_content_root():
            tag_noise = False
        semantic_noise = (
            tag_noise
            or self.noise_match()
            or role in {"navigation", "banner", "complementary", "contentinfo"}
        )
        return semantic_noise and not self.contains_main()

    def _inside_content_root(self) -> bool:
        """祖先链里是否有 <main>/<article> 元素标签。"""
        cur = self.parent
        while cur is not None:
            if cur.tag in {"main", "article"}:
                return True
            cur = cur.parent
        return False

    def contains_main(self) -> bool:
        """块内是否含正文容器标记；嵌套节点有限，遍历成本可忽略。"""
        stack = [self]
        while stack:
            node = stack.pop()
            if node is not self:
                if (node.attr_tokens("id") & {"main", "main-content"}
                        or node.attr_tokens("class") & MAIN_ATTR_TOKENS
                        or node.attrs.get("role", "").strip().lower() == "main"):
                    return True
            stack.extend(c for c in node.children if isinstance(c, _Element))
        return False


def _build_dom(html: str) -> _Element:
    """用标准库把 HTML 解析成最小树。容忍标签失配：闭合标签只弹到最近同名祖先。"""
    root = _Element("#root", {}, None)
    stack = [root]

    class _TreeBuilder(HTMLParser):
        def handle_starttag(self, tag, attrs):
            node = _Element(tag, {k: (v or "") for k, v in attrs}, stack[-1])
            stack[-1].children.append(node)
            if tag not in VOID_TAGS:
                stack.append(node)

        def handle_startendtag(self, tag, attrs):
            stack[-1].children.append(_Element(tag, {k: (v or "") for k, v in attrs}, stack[-1]))

        def handle_endtag(self, tag):
            for i in range(len(stack) - 1, 0, -1):
                if stack[i].tag == tag:
                    del stack[i:]
                    return

        def handle_data(self, data):
            if data:
                stack[-1].children.append(data)

    builder = _TreeBuilder(convert_charrefs=True)
    builder.feed(html)
    builder.close()
    return root


def _serialize(node: _Element) -> str:
    """把去噪后的 DOM 重新序列化成 HTML，交给 html2text 转 Markdown。"""
    parts: list[str] = []

    def visit(element: _Element) -> None:
        if element.tag == "#root":
            for child in element.children:
                if isinstance(child, str):
                    parts.append(_html_escape(child, quote=False))
                else:
                    visit(child)
            return
        if element.is_noise():
            return
        attrs = "".join(
            f' {k}="{_html_escape(v, quote=True)}"'
            for k, v in element.attrs.items()
        )
        parts.append(f"<{element.tag}{attrs}>")
        for child in element.children:
            if isinstance(child, str):
                parts.append(_html_escape(child, quote=False))
            else:
                visit(child)
        if element.tag not in VOID_TAGS:
            parts.append(f"</{element.tag}>")

    visit(node)
    return "".join(parts)


def _iter_elements(node: _Element):
    """深度优先遍历 DOM 里所有元素节点。"""
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        stack.extend(c for c in reversed(cur.children) if isinstance(c, _Element))


def _absolutize_links(root: _Element, page_url: str) -> None:
    """把 DOM 里 <a href> 的相对链接转成绝对地址（对齐 Firecrawl）。

    <base href> 优先作为基准；mailto:/javascript:/tel:/data: 等非 http(s)
    scheme 与纯锚点保持原样；已是绝对地址的不再处理。
    """
    if not page_url:
        return
    base_url = page_url
    for node in _iter_elements(root):
        if node.tag == "base" and node.attrs.get("href"):
            try:
                candidate = urljoin(page_url, node.attrs["href"].strip())
                if urlsplit(candidate).scheme in {"http", "https"}:
                    base_url = candidate
                break
            except ValueError:
                break
    for node in _iter_elements(root):
        if node.tag != "a":
            continue
        href = node.attrs.get("href", "").strip()
        if not href or href.startswith("#"):
            continue
        parsed = urlsplit(href)
        if parsed.scheme:
            continue  # 绝对地址或非 http scheme（mailto: 等）都保持原样
        try:
            node.attrs["href"] = urljoin(base_url, href)
        except ValueError:
            pass


def _has_visible_text(html: str) -> bool:
    """流式判断 HTML 是否还有非空文本，用于去噪后的空结果兜底。"""
    class _TextProbe(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.found = False

        def handle_data(self, data):
            if data.strip():
                self.found = True

    probe = _TextProbe()
    try:
        probe.feed(html)
    except Exception:
        return True  # 探测失败时宁可不兜底，也不丢正文
    return probe.found


def _extract_main_html(html: str, page_url: str = "") -> str:
    """去噪后重序列化；若把正文删空则回退原 HTML（对齐 Firecrawl 的空结果兜底）。

    提供 page_url 时，正文里的相对链接会转成绝对地址。
    """
    try:
        dom = _build_dom(html)
        if page_url:
            _absolutize_links(dom, page_url)
        cleaned = _serialize(dom)
    except Exception as error:  # 解析异常绝不破坏抓取结果
        logger.warning("html main-content extraction failed: %s", error)
        return html
    if not _has_visible_text(cleaned):
        # 兜底回原文时也要把相对链接绝对化，保持输出一致。
        if page_url:
            try:
                original_dom = _build_dom(html)
                _absolutize_links(original_dom, page_url)
                return _serialize(original_dom)
            except Exception:
                pass
        return html
    return cleaned


def _strip_html(html: str) -> str:
    parser = html2text.HTML2Text()
    # 保留行内链接 [文字](url)（inline_links 默认 True），文档/参考类页面的链接
    # 本身是信息；脚注式会把 URL 堆到正文末尾浪费 token，故不用。
    parser.ignore_links = False
    parser.ignore_images = True  # Image references are returned separately.
    parser.ignore_emphasis = True
    parser.body_width = 0
    text = parser.handle(html)
    text = EMPTY_MARKDOWN_LINK.sub("", text)  # 去掉图片被忽略后留下的空链接
    return "\n".join(line.rstrip() for line in text.splitlines() if line.strip())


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
            text = _strip_html(_extract_main_html(text, str(response.url)))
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


def _web_fetch_sync(url: str, raw_html: bool = False, context=None) -> ToolResult:
    from ..async_io import cancellable, OperationCancelled
    cancelled = (context or {}).get("cancelled") or {}
    try:
        return asyncio.run(cancellable(_web_fetch(url, raw_html=raw_html), lambda: cancelled.get("value", False)))
    except OperationCancelled:
        return ToolResult("网页读取已停止", code="CANCELLED")


def register_web_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(
        name="web_fetch",
        description="通过 HTTP 抓取网页，返回 JSON：content 为正文（HTML 转 Markdown，保留行内链接 [文字](url)，已去噪导航/页脚/广告等），images 为页面图片列表（每项含绝对地址 url 和说明 alt，同一张图的不同尺寸只保留一条，不下载图片）。仅在发生跳转时给 url（真实地址），非 Markdown 时给 format，被截断时给 truncated，图片超过 10 张时给 images_total。正文最多 40000 字符。支持文本、JSON、XML；不执行 JavaScript、不共享浏览器登录态。动态页面或 401/403 请使用浏览器；404 请检查地址。临时网络/服务器错误自动有限重试。",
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
