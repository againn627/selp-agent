"""发模型前的图片归一化：降分辨率 + 可选合并，节省视觉 token。

所有图片最终都经 llm.vision.image_data_url 转成 base64 发给模型，视觉 token
按像素计费而非字节，所以这里在生成 base64 之前把图片压到合理尺寸：

- 单图：长边超过 MAX_SIDE 才缩小，小图原样保留；
- 多图：默认合成一张网格图（每格先缩放并标序号），大幅降低发送张数；
- 模型读不清时可让 read_image 传 merge=false，逐张看（各自降分辨率，不合并）。

Pillow 可能不在精简安装包里（打包 spec 曾把它列为排除项）。缺失时本模块
整体不可用，调用方应优雅降级为「不处理、直接发原图」，绝不能因此让图片
功能崩溃。
"""
from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path

from ..config import USER_DATA_DIR

logger = logging.getLogger(__name__)

# 处理后的图片落到 attachments/processed，按内容哈希命名，天然去重、可反复命中。
PROCESSED_DIR = USER_DATA_DIR / "attachments" / "processed"

MAX_SIDE = 1024       # 单图最长边上限，超过才缩小
TILE = 512            # 合并网格里每格的边长
MAX_MERGE = 12        # 一张合成图最多放多少张源图
MERGE_COLUMNS = 3     # 合并网格列数

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

try:
    from PIL import Image, ImageDraw  # noqa: F401
    _PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - 取决于安装环境
    _PIL_AVAILABLE = False


def available() -> bool:
    """Pillow 是否可用；不可用时节流方应跳过处理、直接发原图。"""
    return _PIL_AVAILABLE


def _is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTENSIONS and path.is_file()


def _load_rgb(path: Path):
    """读成 RGB：透明图铺白底，灰度/调色板统一转 RGB，避免合成时模式冲突。"""
    image = Image.open(path)
    image.load()
    if image.mode == "RGB":
        return image
    if image.mode == "RGBA":
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.split()[-1])
        return background
    return image.convert("RGB")


def _save_png(image, target: Path) -> Path:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    data = buffer.getvalue()
    target = PROCESSED_DIR / f"{hashlib.sha256(data).hexdigest()}.png"
    if not target.exists():
        PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return target


def resize_image(path_text: str, max_side: int = MAX_SIDE) -> Path:
    """把单图缩到长边 <= max_side；小图或未启用的环境返回原路径。

    返回的路径一定是可直接交给 image_data_url 的本地图片文件。
    """
    path = Path(path_text).expanduser()
    if not _PIL_AVAILABLE or not _is_image(path):
        return path
    try:
        image = _load_rgb(path)
        width, height = image.size
        scale = max_side / max(width, height)
        if scale >= 1.0:
            return path  # 小图不动，避免无谓重编码
        image = image.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            Image.LANCZOS,
        )
        return _save_png(image, path)
    except Exception:
        logger.exception("图片降分辨率失败，回退原图: %s", path)
        return path


def merge_images(paths: list[str], tile: int = TILE, columns: int = MERGE_COLUMNS) -> Path | None:
    """把多张图合成一张网格图，每格先缩放并在左上角标序号。

    返回合成图路径；无有效图片或 Pillow 不可用时返回 None，由调用方回退。
    """
    if not _PIL_AVAILABLE:
        return None
    valid = [Path(p).expanduser() for p in paths if p]
    valid = [p for p in valid if _is_image(p)][:MAX_MERGE]
    if not valid:
        return None
    try:
        if len(valid) == 1:
            return resize_image(str(valid[0]))

        cols = max(1, min(columns, len(valid)))
        rows = (len(valid) + cols - 1) // cols
        canvas = Image.new("RGB", (cols * tile, rows * tile), (244, 246, 249))
        draw = ImageDraw.Draw(canvas)
        for index, path in enumerate(valid):
            image = _load_rgb(path)
            image.thumbnail((tile - 8, tile - 8), Image.LANCZOS)
            col, row = index % cols, index // cols
            left = col * tile + (tile - image.width) // 2
            top = row * tile + (tile - image.height) // 2
            canvas.paste(image, (left, top))
            # 序号：模型据此对应「第几张」，读不清时可只重读某张。
            draw.text((col * tile + 8, row * tile + 6), str(index + 1), fill=(197, 73, 85))
        return _save_png(canvas, valid[0])
    except Exception:
        logger.exception("图片合并失败，回退逐张发送: count=%s", len(valid))
        return None
