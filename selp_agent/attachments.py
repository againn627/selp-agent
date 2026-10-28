"""附件落盘：图片按 sha256 复制到用户数据目录，保证会话历史里的引用长期有效。

用户发图和 read_image 共用同一套规则，避免同一张图在多处各存一份。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .config import USER_DATA_DIR
from .llm.vision import IMAGE_EXTENSIONS, MAX_IMAGE_BYTES

ATTACHMENTS_DIR = USER_DATA_DIR / "attachments"


class AttachmentError(ValueError):
    """附件无法落盘。"""


def store_image(path: Path) -> Path:
    """把图片复制到 attachments/，返回稳定路径。相同内容只会存一份。"""
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise AttachmentError(f"不支持的图片格式: {path.suffix}")
    if not path.is_file():
        raise AttachmentError(f"图片文件不存在: {path}")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise AttachmentError(f"图片超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB 限制: {path}")
    data = path.read_bytes()
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    target = ATTACHMENTS_DIR / f"{hashlib.sha256(data).hexdigest()}{path.suffix.lower()}"
    if not target.exists():
        target.write_bytes(data)
    return target
