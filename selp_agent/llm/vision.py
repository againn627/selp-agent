"""Render typed, file-backed content for model requests."""
from __future__ import annotations
import base64
import mimetypes
from pathlib import Path

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def image_data_url(path_text: str) -> str | None:
    path = Path(path_text).expanduser()
    try:
        if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"
    except OSError:
        return None


def render_content(text: str, parts: list[dict] | None = None) -> str | list[dict]:
    result = [{"type": "text", "text": text or "请查看附件。"}]
    for part in parts or []:
        path = part.get("path", "")
        if part.get("type") == "image":
            url = image_data_url(path)
            result.append({"type": "image_url", "image_url": {"url": url}} if url else {"type": "text", "text": f"图片不可用：{path}"})
        elif part.get("type") in {"file", "directory"}:
            result.append({"type": "text", "text": f"{part['type']}：{path}"})
    return result if parts else text
