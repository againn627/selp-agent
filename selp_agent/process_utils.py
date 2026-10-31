"""子进程启停的公共实现：命令工具与外部服务共用一套进程组处理。"""
from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
from typing import Any


# 命令里出现这些字符就说明用了 shell 语法，必须交给 shell 解释
_SHELL_META = re.compile(r"[|&;<>()$`\n]")


def command_argv(command: str) -> list[str] | None:
    """把单条命令拆成 argv；含 shell 语法时返回 None，由调用方交给 shell 执行。

    使用户能直接写 ``"D:\\xxx\\python.exe" -m app.server``：引号包住可执行文件
    在 cmd 里合法，在 pwsh 里却是语法错误，拆成 argv 后就不受任何 shell 影响。
    """
    if _SHELL_META.search(command):
        return None
    tokens = [token.strip('"').strip("'") for token in shlex.split(command, posix=False)]
    return [token for token in tokens if token] or None


def popen_group_options() -> dict[str, Any]:
    """让子进程独立成组，便于整棵树一起结束。"""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def terminate_process_tree(process: subprocess.Popen, wait_seconds: float = 3.0) -> None:
    """Terminate the shell and its complete child process tree."""
    if process.poll() is not None:
        return

    if os.name == "nt":
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                timeout=wait_seconds,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode != 0 and process.poll() is None:
                process.kill()
        except Exception:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=wait_seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()

    try:
        process.wait(timeout=wait_seconds)
    except subprocess.TimeoutExpired:
        process.kill()
