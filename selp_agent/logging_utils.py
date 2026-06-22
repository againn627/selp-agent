"""日志工具：统一控制台和文件日志输出。"""

from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from .config import USER_DATA_DIR


_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_LOGGER_INITIALIZED = False


def setup_logging(log_path: str | None = None) -> None:
    """初始化全局日志配置。重复调用时只生效一次。"""
    global _LOGGER_INITIALIZED
    if _LOGGER_INITIALIZED:
        return

    if log_path is None:
        log_path = str(USER_DATA_DIR / "logs" / "selp-agent.log")

    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(_LOG_FORMAT)
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    file_handler = TimedRotatingFileHandler(
        path,
        when="D",
        interval=1,
        backupCount=30,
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
