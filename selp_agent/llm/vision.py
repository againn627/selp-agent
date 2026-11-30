"""Render typed, file-backed content for model requests."""
from __future__ import annotations
import base64
import mimetypes
from pathlib import Path

from .vision_image import prepare_image

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def image_data_url(path_text: str) -> str | None:
    path = Path(path_text).expanduser()
    try:
        if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        path = prepare_image(str(path)).path
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"
    except OSError:
        return None


def render_content(text: str, parts: list[dict] | None = None) -> str | list[dict]:
    result = [{"type": "text", "text": text or "请查看附件。"}]
    for part in parts or []:
        kind = part.get("type")
        if kind == "image":
            url = image_data_url(part.get("path", ""))
            result.append({"type": "image_url", "image_url": {"url": url}} if url else {"type": "text", "text": f"图片不可用：{part.get('path', '')}"})
        elif kind in {"file", "directory"}:
            result.append({"type": "text", "text": f"{kind}：{part['path']}"})
    return result if parts else text
