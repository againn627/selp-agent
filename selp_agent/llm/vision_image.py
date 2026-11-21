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
CANVAS_MAX = 2048     # 合并图画布长边上限：受控才不会被模型侧二次降采样
MAX_PER_SHEET = 6     # 一张合并图最多放几张源图（实测 6 张竖图文字仍清晰）
MAX_IMAGES_PER_MESSAGE = 30  # 一次请求/一次 read_image 最多处理的图片张数（统一口径）
MERGE_GAP = 8         # 格子间距
MERGE_PAD = 8         # 画布内边距
LABEL_H = 28          # 每格顶部留给序号的带子，绝不压图片内容

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

try:
    from PIL import Image, ImageDraw  # noqa: F401
    _PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - 取决于安装环境
    _PIL_AVAILABLE = False


def available() -> bool:
    """Pillow 是否可用；不可用时节流方应跳过处理、直接发原图。"""
    return _PIL_AVAILABLE


def merged_image_count(source_count: int) -> int:
    """n 张源图经 render_content 合并后实际会发出几张图，作为计数的唯一口径。

    与 merge_images 的分页规则一致（每组最多 MAX_PER_SHEET 张）：
      0 张 -> 0；1 张 -> 1；2~6 张 -> 1；7~12 张 -> 2；依此类推。
    CONTEXT_IMAGE_KEEP 和 token 估算都按这个口径数，避免"发 6 张只剩 5 张"
    这类"按原始附件数计数、却按合并结果发送"的错位。
    """
    if source_count <= 0:
        return 0
    if source_count == 1:
        return 1
    return (source_count + MAX_PER_SHEET - 1) // MAX_PER_SHEET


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


def _save_png(image) -> Path:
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
        return _save_png(image)
    except Exception:
        logger.exception("图片降分辨率失败，回退原图: %s", path)
        return path


def _best_grid(cells: list[tuple[int, int]], canvas: int) -> tuple[int, int, int, int, float]:
    """给一组格子(宽,高)，选列数使整图长边<=canvas且每格尽量大。

    返回 (cols, rows, cell_w, cell_h, scale)。scale<=1 时整体等比缩小以塞进画布。
    """
    n = len(cells)
    best = None
    for cols in range(1, n + 1):
        rows = (n + cols - 1) // cols
        cell_w = max(w for w, _ in cells)
        cell_h = max(h for _, h in cells)
        total_w = cols * cell_w + (cols + 1) * MERGE_GAP
        total_h = rows * cell_h + (rows + 1) * MERGE_GAP
        scale = min(1.0, canvas / max(total_w, total_h))
        score = cell_w * cell_h * scale * scale  # 缩放后每格面积，越大越好
        if best is None or score > best[0]:
            best = (score, cols, rows, cell_w, cell_h, scale)
    _, cols, rows, cell_w, cell_h, scale = best
    return cols, rows, max(1, round(cell_w * scale)), max(1, round(cell_h * scale)), scale


def _build_sheet(images: list, labels: list[int]) -> Path:
    """把一组已加载图片铺成一张合并图，labels 是每张图对应的全局序号。"""
    # 先给每张图定一个"目标上界"：长边不超过画布一半，保持比例。
    base = CANVAS_MAX // 2
    cells = []
    for im in images:
        s = min(1.0, base / max(im.size))
        cells.append((max(1, round(im.width * s)), max(1, round(im.height * s)) + LABEL_H))
    cols, rows, cw, ch, _ = _best_grid(cells, CANVAS_MAX)

    canvas = Image.new("RGB",
                       (cols * cw + (cols + 1) * MERGE_GAP, rows * ch + (rows + 1) * MERGE_GAP),
                       (238, 240, 243))
    draw = ImageDraw.Draw(canvas)
    for index, (im, label) in enumerate(zip(images, labels)):
        col, row = index % cols, index // cols
        x = col * (cw + MERGE_GAP) + MERGE_GAP
        y = row * (ch + MERGE_GAP) + MERGE_GAP
        avail_h = ch - LABEL_H
        s = min(cw / im.width, avail_h / im.height)
        rw, rh = max(1, round(im.width * s)), max(1, round(im.height * s))
        px = x + (cw - rw) // 2
        py = y + LABEL_H + (avail_h - rh) // 2
        canvas.paste(im.resize((rw, rh), Image.LANCZOS), (px, py))
        # 序号放在顶部独立标签带，不压图片内容。
        draw.text((x + 6, y + 6), f"#{label}", fill=(197, 73, 85))
    return _save_png(canvas)


def merge_images(paths: list[str], max_per_sheet: int = MAX_PER_SHEET) -> list[Path]:
    """把多张图合并成一张或多张网格图，保持比例、序号不遮内容。

    - 每组最多 max_per_sheet 张（实测 6 张竖图文字仍清晰）；
    - 每张合并图画布长边<=CANVAS_MAX，自适应选列数让每格尽量大；
    - 超过一组自动分页，序号全局连续（第2张从 #7 开始）；
    - 返回 Path 列表，调用方应把每个都作为独立 image_url 发出。

    无有效图片或 Pillow 不可用时返回空列表，由调用方回退逐张发送。
    """
    if not _PIL_AVAILABLE:
        return []
    valid = [Path(p).expanduser() for p in paths if p]
    valid = [p for p in valid if _is_image(p)]
    if not valid:
        return []
    try:
        images = [_load_rgb(p) for p in valid]
        sheets: list[Path] = []
        for start in range(0, len(images), max_per_sheet):
            chunk = images[start:start + max_per_sheet]
            labels = list(range(start + 1, start + 1 + len(chunk)))
            sheets.append(_build_sheet(chunk, labels))
        return sheets
    except Exception:
        logger.exception("图片合并失败，回退逐张发送: count=%s", len(valid))
        return []
