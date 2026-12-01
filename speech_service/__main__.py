"""python -m speech_service → 启动本地语音识别服务。

这里是启动入口，不用 uvicorn 命令行的原因：
/v1/audio/shutdown 需要拿到 uvicorn.Server 实例才能优雅退出。
"""
from __future__ import annotations

import socket
import sys


def main() -> int:
    from speech_service.lifecycle import watch_owner
    watch_owner()
    from speech_service.config import ConfigError, load_config

    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"\n[配置有问题] {exc}\n", file=sys.stderr)
        return 1

    probe = "127.0.0.1" if cfg.host in ("0.0.0.0", "::") else cfg.host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        busy = sock.connect_ex((probe, cfg.port)) == 0
    if busy:
        print(
            f"\n[启动失败] 端口 {cfg.port} 已被占用。\n"
            f"  1) 可能服务已经在跑了：浏览器打开 http://127.0.0.1:{cfg.port}/health\n"
            f"  2) 想换端口：改 config.toml 的 port，或设环境变量 ASR_PORT=9000\n"
            f"  3) 想知道是谁占着：netstat -ano | findstr {cfg.port}\n",
            file=sys.stderr,
        )
        return 1

    import uvicorn

    from speech_service import server as server_module

    # 用 Server 实例而不是 uvicorn.run：/v1/audio/shutdown 要拿它置 should_exit
    # 纯 HTTP 服务（transcribe/tts/health/shutdown），不需要 WebSocket。
    # 显式用纯 Python 实现：新版 uvicorn 的 auto 模式会优先加载可选的 C 扩展
    # （websockets / httptools），私有运行时里没有或有残留时会启动失败。
    # h11 是纯 Python 且随 uvicorn 安装，稳定可靠。
    uvicorn_config = uvicorn.Config(
        server_module.app, host=cfg.host, port=cfg.port, log_level="info",
        ws="none", http="h11",
    )
    app_server = uvicorn.Server(uvicorn_config)
    server_module.app.state.server = app_server
    app_server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
