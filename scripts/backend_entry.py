"""Frozen executable entry point for the Selp Agent backend."""

import os
import sys
from multiprocessing import freeze_support
from pathlib import Path


if __name__ == "__main__":
    freeze_support()
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        # 无控制台启动时 uvicorn 仍会检查输出流是否支持彩色日志。
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
        # server 导入期间就会初始化 cl100k_base。
        os.environ["TIKTOKEN_CACHE_DIR"] = str(Path(sys._MEIPASS) / "runtimes")

    from selp_agent.server import main

    main()
