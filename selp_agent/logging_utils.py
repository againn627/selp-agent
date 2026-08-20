"""日志工具：统一控制台和文件日志输出。"""

from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import USER_DATA_DIR


_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_LOGGER_INITIALIZED = False
MB = 1024 * 1024
APP_LOG_MAX_BYTES = 10 * MB
APP_LOG_BACKUPS = 5
BACKGROUND_LOG_MAX_BYTES = 20 * MB
BACKGROUND_LOG_BACKUPS = 2


def cleanup_log_directory(
    directory: Path,
    max_age_days: int,
    max_total_bytes: int,
    protected: set[Path] | None = None,
) -> None:
    """Delete expired logs, then oldest files until the directory is under its cap."""
    if not directory.is_dir():
        return
    protected_paths = {path.resolve() for path in (protected or set())}

    def files_with_stats():
        result = []
        try:
            candidates = list(directory.iterdir())
        except OSError:
            return result
        for path in candidates:
            try:
                if path.is_file():
                    result.append((path, path.stat()))
            except OSError:
                continue
        return result

    cutoff = time.time() - max_age_days * 86400
    for path, info in files_with_stats():
        if path.resolve() not in protected_paths and info.st_mtime < cutoff:
            try:
                path.unlink()
            except OSError:
                pass

    files = files_with_stats()
    total = sum(info.st_size for _, info in files)
    for path, info in sorted(files, key=lambda item: item[1].st_mtime):
        if total <= max_total_bytes:
            break
        if path.resolve() in protected_paths:
            continue
        try:
            path.unlink()
            total -= info.st_size
        except OSError:
            pass


def setup_logging(log_path: str | None = None) -> None:
    """初始化全局日志配置。重复调用时只生效一次。"""
    global _LOGGER_INITIALIZED
    if _LOGGER_INITIALIZED:
        return

    if log_path is None:
        log_path = str(USER_DATA_DIR / "logs" / "selp-agent.log")

    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cleanup_log_directory(
        path.parent,
        max_age_days=14,
        max_total_bytes=100 * MB,
        protected={path, path.parent / "selp-agent-electron.log"},
    )
    cleanup_log_directory(
        USER_DATA_DIR / "background_processes",
        max_age_days=7,
        max_total_bytes=200 * MB,
    )

    formatter = logging.Formatter(_LOG_FORMAT)
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    file_handler = RotatingFileHandler(
        path,
        maxBytes=APP_LOG_MAX_BYTES,
        backupCount=APP_LOG_BACKUPS,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    _LOGGER_INITIALIZED = True
    logging.getLogger(__name__).info("日志系统已初始化，输出文件: %s", path)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
