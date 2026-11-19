"""手机端 PWA 静态托管。

selp-app 是手机端前端项目（已合并进本仓库），这里只托管它的构建产物（dist），
使手机端页面与 /remote/* 接口同源，从而不需要 CORS。打包时由
build-installer 把 selp-app/dist 复制到后端资源目录。

路径查找顺序：
1. 环境变量 SELPA_PWA_DIR（显式指定，便于开发调试）
2. 打包后 exe 同级的 pwa/ 目录（sys.frozen）
3. 开发态仓库内的 selp-app/dist
找不到时不注册任何路由，后端 API 行为完全不变。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from ..logging_utils import get_logger

logger = get_logger("selp_agent.remote.pwa")

_FALLBACK_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>远程访问</title></head>
<body style="font-family:system-ui;max-width:560px;margin:60px auto;padding:0 20px;line-height:1.7;color:#333">
<h2>远程访问页面未打包</h2>
<p>后端未找到 selp-app 的构建产物，API 仍可正常使用。</p>
<p>请先在 selp-app 目录执行 npm run build，或设置环境变量 <code>SELPA_PWA_DIR</code> 指向 dist 目录后重启。</p>
</body></html>"""


def _candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    env_dir = os.environ.get("SELPA_PWA_DIR", "").strip()
    if env_dir:
        dirs.append(Path(env_dir))
    if getattr(sys, "frozen", False):
        # PyInstaller onedir：exe 所在目录
        exe_dir = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        dirs.append(exe_dir / "pwa")
        dirs.append(Path(sys.executable).parent / "pwa")
    else:
        repo = Path(__file__).resolve().parents[2]  # selp-agent/
        dirs.append(repo / "selp-app" / "dist")
        dirs.append(repo / "pwa")
    return dirs


def find_pwa_dir() -> Path | None:
    for directory in _candidate_dirs():
        if (directory / "index.html").is_file():
            return directory
    return None


def mount_pwa(app: FastAPI) -> None:
    """在应用上挂载手机端 PWA；没有产物时注册一个说明页，不影响 API。"""
    pwa_dir = find_pwa_dir()
    if pwa_dir is None:
        logger.info("未找到 selp-app 构建产物，跳过 PWA 挂载（API 不受影响）")

        @app.get("/", include_in_schema=False)
        def _pwa_missing() -> HTMLResponse:
            return HTMLResponse(_FALLBACK_HTML)

        return

    logger.info("挂载手机端 PWA: %s", pwa_dir)

    # 静态资源先注册，避免 / 路由吞掉子路径。
    assets_dir = pwa_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="pwa-assets")

    @app.get("/", include_in_schema=False)
    def _pwa_index() -> FileResponse:
        return FileResponse(str(pwa_dir / "index.html"))

    # SPA / PWA 的杂项根目录文件（sw.js、manifest、图标等）。
    @app.get("/{pwa_file:path}", include_in_schema=False)
    def _pwa_static(pwa_file: str):
        target = (pwa_dir / pwa_file).resolve()
        # 防目录穿越：只允许读取 pwa_dir 内的文件。
        if not str(target).startswith(str(pwa_dir.resolve())) or not target.is_file():
            return FileResponse(str(pwa_dir / "index.html"))
        return FileResponse(str(target))
