"""图片按独立的像素块预算预处理；原始附件始终保留。"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
from dataclasses import dataclass
from pathlib import Path

from ..config import USER_DATA_DIR

logger = logging.getLogger(__name__)
PROCESSED_DIR = USER_DATA_DIR / "attachments" / "processed"
PATCH_SIZE = 32
MAX_PATCHES = 8192
MAX_IMAGES_PER_MESSAGE = 30

# 未知模型的上下文预算近似值，不代表服务端计费规则。实际用量仍取服务端 usage。
TOKENS_PER_PATCH_ESTIMATE = 2
MIN_IMAGE_TOKEN_ESTIMATE = 256

try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - 安装环境缺少 Pillow 时保留图片功能
    _PIL_AVAILABLE = False


@dataclass(frozen=True)
class PreparedImage:
    path: Path
    width: int
    height: int


def patch_count(width: int, height: int) -> int:
    return ((width + PATCH_SIZE - 1) // PATCH_SIZE) * ((height + PATCH_SIZE - 1) // PATCH_SIZE)


def output_dimensions(width: int, height: int) -> tuple[int, int]:
    """不限制长宽，仅按取整后的块数等比缩小，不放大。"""
    if patch_count(width, height) <= MAX_PATCHES:
        return width, height
    low, high = 0.0, 1.0
    # 块数随缩放比例单调递增；直接检查取整后的尺寸，长截图也不会超预算。
    for _ in range(48):
        scale = (low + high) / 2
        size = max(1, int(width * scale)), max(1, int(height * scale))
        if patch_count(*size) <= MAX_PATCHES:
            low = scale
        else:
            high = scale
    return max(1, int(width * low)), max(1, int(height * low))


def prepare_image(path_text: str) -> PreparedImage:
    """唯一缩放入口：预算内直接引用原文件，超预算缓存独立 PNG 副本。"""
    path = Path(path_text).expanduser()
    if not _PIL_AVAILABLE:
        return PreparedImage(path, 0, 0)
    try:
        with Image.open(path) as image:
            width, height = image.size
            target_size = output_dimensions(width, height)
            if target_size == image.size:
                return PreparedImage(path, width, height)
            # 内容和处理规则决定缓存路径；重发时从原图复用，绝不逐次缩小。
            digest = hashlib.sha256(
                f"patches:{PATCH_SIZE}:{MAX_PATCHES}:v1:".encode() + path.read_bytes()
            ).hexdigest()
            target = PROCESSED_DIR / f"{digest}.png"
            if not target.is_file():
                image.load()
                if image.mode not in {"RGB", "RGBA"}:
                    image = image.convert("RGBA" if "transparency" in image.info else "RGB")
                resized = image.resize(target_size, Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                resized.save(buffer, format="PNG")
                PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
                target.write_bytes(buffer.getvalue())
            return PreparedImage(target, *target_size)
    except Exception:
        logger.exception("图片预处理失败，回退原图: %s", path)
        return PreparedImage(path, 0, 0)


def _estimate_dimensions(width: int, height: int) -> int:
    patches = patch_count(*output_dimensions(width, height))
    return max(MIN_IMAGE_TOKEN_ESTIMATE, patches * TOKENS_PER_PATCH_ESTIMATE)


def estimate_image_tokens(source: str) -> int:
    """原附件与已编码请求使用同一尺寸口径；不把 base64 当成文本 token。"""
    if _PIL_AVAILABLE:
        try:
            if source.startswith("data:"):
                data = base64.b64decode(source.split(",", 1)[1])
                image_source = io.BytesIO(data)
            else:
                image_source = Path(source).expanduser()
            with Image.open(image_source) as image:
                return _estimate_dimensions(*image.size)
        except Exception:
            pass
    return MAX_PATCHES * TOKENS_PER_PATCH_ESTIMATE
