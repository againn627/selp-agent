"""shell: 命令执行工具"""

import os
import re
import shlex
import subprocess
import tempfile

from .base import ToolDef, ToolRegistry
from ..config import get_work_dir
from ..runtime_manager import shared_runtime


def _resolve_python(command: str) -> str:
    """让命令开头的 python/python3 明确使用共享解释器。"""
    cmd = command.strip()
    match = re.match(r"(?i)^python(?:3(?:\.\d+)?)?(?:\.exe)?(?=\s|$)", cmd)
    if match:
        python = str(shared_runtime.python_executable)
        quoted = f'"{python}"' if os.name == "nt" else shlex.quote(python)
        return quoted + cmd[match.end():]
    return cmd


def _run_shell(command: str, timeout: int = 30) -> str:
    tmp_path = None
    try:
        try:
            shared_runtime.prepare_for_command(command)
        except Exception as exc:
            return f"运行环境准备失败: {exc}"

        # 对 python -c 的多行代码：提取代码写入临时 .py 文件执行，避免 cmd.exe 截断
        # 也避免把换行替换成空格后破坏 Python 缩进。
        stripped = command.strip()
        python_c = re.match(r"(?is)^python(?:3(?:\.\d+)?)?(?:\.exe)?\s+-c\s+", stripped)
        python_command = re.match(
            r"(?i)^python(?:3(?:\.\d+)?)?(?:\.exe)?(?=\s|$)", stripped
        )
        if python_c and "\n" in stripped:
            code = stripped[python_c.end():].strip()
            # 去掉 Agent 可能包裹的外层引号
            if (code.startswith('"') and code.endswith('"')) or (code.startswith("'") and code.endswith("'")):
                code = code[1:-1]
            fd, tmp_path = tempfile.mkstemp(suffix=".py")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(code)
            python = str(shared_runtime.python_executable)
            if os.name == "nt":
                command = subprocess.list2cmdline([python, tmp_path])
            else:
                command = f"{shlex.quote(python)} {shlex.quote(tmp_path)}"
        elif python_command:
            # 其他 python 命令（非 -c）：简单替换换行为空格，通常无缩进问题
            command = command.replace("\r\n", " ").replace("\n", " ")
            command = _resolve_python(command)

        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            timeout=timeout,
            cwd=str(get_work_dir()),
            env=shared_runtime.build_env(),
        )
        # 安全解码：Windows 中文环境优先 GBK，其次 UTF-8
        def _safe_decode(data: bytes) -> str:
            if not data:
                return ""
            for enc in ("gbk", "utf-8"):
                try:
                    return data.decode(enc).strip()
                except (UnicodeDecodeError, LookupError):
                    continue
            return data.decode("utf-8", errors="replace").strip()

        stdout = _safe_decode(result.stdout or b"")
        stderr = _safe_decode(result.stderr or b"")
        if stdout:
            return stdout
        if stderr:
            return stderr
        return "命令执行完成，无输出。"
    except subprocess.TimeoutExpired:
        return f"命令超时 ({timeout}s): {command[:100]}"
    except Exception as e:
        return f"执行失败: {e}"
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def register_shell_tools(registry: ToolRegistry) -> None:
    registry.register(ToolDef(
        name="run_shell",
        description=(
            "执行 shell 命令。command 为要执行的命令，timeout 为超时秒数(默认30)。"
            "\nPython、pip、Node.js、npm 和 npx 会自动使用所有 Skill 共用的运行环境；"
            "首次使用对应运行时时会自动下载，无需手动指定解释器路径。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要执行的 shell 命令"},
                "timeout": {"type": "integer", "description": "超时秒数"},
            },
            "required": ["command"],
        },
        handler=_run_shell,
    ))
