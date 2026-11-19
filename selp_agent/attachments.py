"""附件落盘：图片按 sha256 复制到用户数据目录，保证会话历史里的引用长期有效。

用户发图和 read_image 共用同一套规则，避免同一张图在多处各存一份。
"""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path

from .config import USER_DATA_DIR
from .llm.vision import IMAGE_EXTENSIONS, MAX_IMAGE_BYTES

ATTACHMENTS_DIR = USER_DATA_DIR / "attachments"
# 手机端上传的文件落到 app/uploads/<日期>/，与图片去重目录分开。
UPLOADS_ROOT = USER_DATA_DIR / "app" / "uploads"
MAX_UPLOAD_BYTES = 100 * 1024 * 1024


def _safe_filename(name: str) -> str:
    """清洗上传文件名：去掉目录成分和控制字符，避免越界/乱码。"""
    name = (name or "").replace('\\', '/').split('/')[-1].strip()
    name = re.sub(r'[\x00-\x1f\x7f]', '', name)
    name = name.strip(' .')
    return name[:200] or "file"


def store_upload(filename: str, data: bytes) -> Path:
    """把手机上传的文件写入 app/uploads/<日期>/，返回绝对路径。

    同名文件自动加 -2/-3 后缀，不覆盖；日期目录按服务器当天归集。
    """
    if len(data) > MAX_UPLOAD_BYTES:
        raise AttachmentError(f"文件超过 {MAX_UPLOAD_BYTES // 1024 // 1024} MB 限制")
    safe = _safe_filename(filename)
    target_dir = UPLOADS_ROOT / date.today().strftime("%Y-%m-%d")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / safe
    if target.exists():
        stem, suffix = target.stem, target.suffix
        counter = 2
        while True:
            candidate = target_dir / f"{stem}-{counter}{suffix}"
            if not candidate.exists():
                target = candidate
                break
            counter += 1
    target.write_bytes(data)
    return target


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
