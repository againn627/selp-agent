"""shell: 命令执行工具"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .base import ToolDef, ToolRegistry


_PYTHON_ENV = None  # 缓存，避免每次重复计算


def _get_env_with_python_path():
    """复制当前环境变量，并把当前 Python 环境的可执行目录置顶 PATH。
    这样 pip、python、pytest 等命令都会优先使用 Agent 所在的虚拟环境。"""
    global _PYTHON_ENV
    if _PYTHON_ENV is not None:
        return _PYTHON_ENV

    env = os.environ.copy()
    python_dir = Path(sys.executable).parent
    extra_paths = [str(python_dir)]

    # Windows: Scripts 目录; Linux/macOS: bin 目录
    scripts_dir = python_dir / "Scripts"
    if scripts_dir.exists():
        extra_paths.append(str(scripts_dir))
    bin_dir = python_dir / "bin"
    if bin_dir.exists():
        extra_paths.append(str(bin_dir))

    path_sep = os.pathsep
    env["PATH"] = path_sep.join(extra_paths) + path_sep + env.get("PATH", "")
    _PYTHON_ENV = env
    return env


def _resolve_python(command: str) -> str:
    """兜底：把 python3 替换为当前运行的 Python 解释器路径
    （Windows conda 通常没有 python3.exe，但 Agent 可能生成 python3 命令）。"""
    cmd = command.strip()
    for prefix in ("python3 ", "python3"):
        if cmd.lower().startswith(prefix):
            rest = cmd[len(prefix):]
            return sys.executable + rest
    return cmd


def _run_shell(command: str, timeout: int = 30) -> str:
    command = _resolve_python(command)
    tmp_path = None
    try:
        # 对 python -c 的多行代码：提取代码写入临时 .py 文件执行，避免 cmd.exe 截断
        # 也避免把换行替换成空格后破坏 Python 缩进。
        stripped = command.strip()
        lowered = stripped.lower()
        if lowered.startswith(("python -c ", "python3 -c ")) and "\n" in stripped:
            prefix = "python -c " if lowered.startswith("python -c ") else "python3 -c "
            code = stripped[len(prefix):].strip()
            # 去掉 Agent 可能包裹的外层引号
            if (code.startswith('"') and code.endswith('"')) or (code.startswith("'") and code.endswith("'")):
                code = code[1:-1]
            fd, tmp_path = tempfile.mkstemp(suffix=".py")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(code)
            command = f"{sys.executable} {tmp_path}"
        elif lowered.startswith(("python ", "python3 ")):
            # 其他 python 命令（非 -c）：简单替换换行为空格，通常无缩进问题
            command = command.replace("\r\n", " ").replace("\n", " ")

        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            timeout=timeout,
            cwd=str(Path.cwd()),
            env=_get_env_with_python_path(),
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
            "\n注意：执行 Python 脚本时，Agent 会自动使用当前运行的 Python 虚拟环境，"
            "无需手动指定解释器路径。"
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
