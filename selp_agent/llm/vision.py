"""Render typed, file-backed content for model requests."""
from __future__ import annotations
import base64
import mimetypes
from pathlib import Path

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def image_data_url(path_text: str, *, resize: bool = True) -> str | None:
    path = Path(path_text).expanduser()
    try:
        if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        # 发模型前降分辨率：视觉 token 按像素计费，大图先缩到长边 <=1024。
        # Pillow 不可用或缩略失败时 resize_image 回退原路径，不影响发送。
        # resize=False 用于已经按单元格拼好的合并图，避免整张再被缩一次、每格变得过小。
        if resize:
            from .vision_image import available, resize_image
            if available():
                path = resize_image(str(path))
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"
    except OSError:
        return None


def render_content(text: str, parts: list[dict] | None = None, user_upload: bool = False) -> str | list[dict]:
    result = [{"type": "text", "text": text or "请查看附件。"}]
    parts = parts or []

    # 多张图片默认合并（保持比例 + 序号 + 画布受控），大幅降低发送张数与视觉 token。
    # 每组最多 6 张，超过自动分成多张合并图。合并只影响发送副本，不改 attachments 本身；
    # Pillow 不可用/合并失败时回退逐张。
    image_paths = [p.get("path", "") for p in parts if p.get("type") == "image" and p.get("path")]
    # read_image 传 merge=false 时给附件打 no_merge 标记；模型明确要逐张看就别再合并。
    no_merge = any(p.get("no_merge") for p in parts)
    merged_urls: list[str] = []
    if len(image_paths) >= 2 and not no_merge:
        from .vision_image import available, merge_images
        if available():
            sheets = merge_images(image_paths)
            merged_urls = [u for sheet in sheets if (u := image_data_url(str(sheet), resize=False))]

    # 用户上传的多图被合并时，明确告诉模型原始张数与合并后张数，否则模型只看到一句
    # "请查看附件"和一张拼图，不知道"第六张"对应哪个。只陈述事实，不教方法（工具描述已说明）。
    # 仅 user_upload 路径注入：工具反馈自己有文案且带 no_merge，不需要也不该重复。
    if user_upload and merged_urls and len(image_paths) != len(merged_urls):
        result[0]["text"] += (
            f"\n（用户已上传 {len(image_paths)} 张图片，系统自动合并成 {len(merged_urls)} 张。）"
        )

    emitted_images = False
    for part in parts:
        kind = part.get("type")
        if kind == "image":
            if merged_urls:
                if not emitted_images:
                    # 把所有合并图一次性插入（多张时序号连续、各自 <=2048）。
                    result.extend({"type": "image_url", "image_url": {"url": u}} for u in merged_urls)
                    emitted_images = True
                continue
            # no_resize：read_image merge=false 的重读原图，未经压缩，直接发原始字节。
            url = image_data_url(part.get("path", ""), resize=not part.get("no_resize"))
            result.append({"type": "image_url", "image_url": {"url": url}} if url else {"type": "text", "text": f"图片不可用：{part.get('path', '')}"})
        elif kind in {"file", "directory"}:
            result.append({"type": "text", "text": f"{kind}：{part['path']}"})
    return result if parts else text
