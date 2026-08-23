"""本地图片附件转换为 OpenAI 兼容的视觉消息内容。"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
import re
from typing import Any


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024
ATTACHMENT_MARKER = "\n\n附件：\n"
ATTACHMENT_LINE = re.compile(r"^- (文件|图片|目录)：(.+)$")


def image_data_url(path_text: str) -> str | None:
    path = Path(path_text).expanduser()
    if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file():
        return None
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if not mime.startswith("image/"):
            return None
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError:
        return None
    return f"data:{mime};base64,{encoded}"


def image_paths_from_text(content: str) -> list[str]:
    paths: list[str] = []
    for line in content.splitlines():
        match = ATTACHMENT_LINE.match(line)
        if not match or match.group(1) not in {"图片", "文件"}:
            continue
        path = match.group(2).strip()
        if Path(path).suffix.lower() in IMAGE_EXTENSIONS and path not in paths:
            paths.append(path)
    return paths


def message_content_with_images(content: str, supports_vision: bool) -> str | list[dict[str, Any]]:
    """保留附件路径文本，并在视觉模型请求中追加图片内容。"""
    if not supports_vision or ATTACHMENT_MARKER not in content:
        return content

    text, attachment_text = content.rsplit(ATTACHMENT_MARKER, 1)
    image_urls: list[str] = []
    for path in image_paths_from_text(attachment_text):
        image_url = image_data_url(path)
        if image_url:
            image_urls.append(image_url)
    if not image_urls:
        return content

    parts: list[dict[str, Any]] = [{"type": "text", "text": content}]
    parts.extend({"type": "image_url", "image_url": {"url": url}} for url in image_urls)
    return parts
