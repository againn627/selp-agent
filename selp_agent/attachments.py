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


def store_quote(text: str) -> Path:
    """长会话引用按内容复用，原文仍随消息保存，附件丢失后可重建。"""
    data = text.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()[:16]
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    path = ATTACHMENTS_DIR / f"quote-{digest}.txt"
    if not path.exists():
        path.write_bytes(data)
    return path


def store_image(path: Path) -> Path:
    """把图片复制到 attachments/，返回稳定路径。相同内容只会存一份。"""
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise AttachmentError(f"不支持的图片格式: {path.suffix}")
    if not path.is_file():
        raise AttachmentError(f"图片文件不存在: {path}")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise AttachmentError(f"图片超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB 限制: {path}")
    data = path.read_bytes()
    return store_image_bytes(data, path.suffix.lower())


def store_image_bytes(data: bytes, suffix: str = ".png", *, name_hint: str = "") -> Path:
    """把图片字节按 sha256 去重落盘到 attachments/，返回稳定路径。

    read_image 下载远程图片后走这里，避免为了落盘先写临时文件。
    """
    if not data:
        raise AttachmentError("图片内容为空")
    if len(data) > MAX_IMAGE_BYTES:
        raise AttachmentError(f"图片超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB 限制: {name_hint}")
    ext = suffix.lower() if suffix.lower() in IMAGE_EXTENSIONS else ".png"
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    # 文件名取 sha256 前 16 位（64 bit，足够唯一）：比完整 64 位短，省模型 token。
    # 与 Electron dialog:save-clipboard-image 的截断长度保持一致，粘贴时已按此命名落盘，
    # 发送时命中同一文件直接复用，不再复制成第二份。
    digest = hashlib.sha256(data).hexdigest()[:16]
    target = ATTACHMENTS_DIR / f"{digest}{ext}"
    if not target.exists():
        target.write_bytes(data)
    return target


def fetch_image_url(url: str, timeout: float = 20.0) -> Path:
    """下载远程图片到 attachments/，返回本地路径。

    只支持 http/https；靠 content-type 判定真实格式，忽略 URL 后缀（很多图片
    CDN 的路径不带扩展名）。大小超过上限直接拒绝，避免把大文件拉进内存。
    """
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise AttachmentError(f"不是有效的图片地址: {url}")
    import httpx

    suffix = Path(parts.path).suffix.lower()
    if suffix not in IMAGE_EXTENSIONS:
        suffix = ".png"
    try:
        with httpx.stream("GET", url, timeout=timeout, follow_redirects=True,
                          headers={"User-Agent": "Mozilla/5.0 (compatible; SelpAgent/0.1)"}) as response:
            response.raise_for_status()
            ctype = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            ctype_suffix = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
                            "image/gif": ".gif", "image/bmp": ".bmp"}.get(ctype)
            if ctype_suffix:
                suffix = ctype_suffix
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_IMAGE_BYTES:
                    raise AttachmentError(f"图片超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB 限制: {url}")
    except AttachmentError:
        raise
    except Exception as exc:
        raise AttachmentError(f"下载图片失败: {exc}") from exc
    return store_image_bytes(bytes(body), suffix, name_hint=url)
