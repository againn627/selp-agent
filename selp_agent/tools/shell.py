"""Shell commands and managed background processes."""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, BinaryIO

from .base import ToolDef, ToolRegistry, ToolResult
from ..config import USER_DATA_DIR, get_work_dir
from ..logging_utils import (
    BACKGROUND_LOG_BACKUPS,
    BACKGROUND_LOG_MAX_BYTES,
    MB,
    cleanup_log_directory,
)
from ..runtime_manager import shared_runtime


# 两个工具的完整说明共用一份环境描述，注册时只填入当前运行时的路径和语法。
RUN_SHELL_DESCRIPTION = """\
执行会自行结束的前台命令，如构建、测试或查询。
- command 必传；timeout 为超时秒数，默认 30。
- 超时或用户停止任务时，终止完整进程树。
- 服务器、代理、watch、开发服务器等常驻程序使用 manage_background_process；直接运行 npx vite 等也属于常驻程序，不能放在前台等待退出。
- 多步骤操作先确认前一步成功且必要输出非空，再进行 JSON、正则或文件解析；输出为空时先查上游，不要直接解析。
- 排查失败时保留 stderr，不要使用 2>$null 隐藏诊断。GUI 程序需要等待退出时使用 Start-Process -Wait -PassThru（Windows 加 -WindowStyle Hidden），并显式检查 ExitCode 和输出文件。
- Python 项目使用该项目自己的解释器与依赖；共享 Python 不保证安装目标项目的依赖。复杂脚本优先通过 write_file 写入临时脚本后执行，避免多层引号与转义。

运行环境：
{environment}

返回简洁文本：执行状态、退出码，以及非空的标准输出和标准错误；失败时附错误码和必要说明。
移除终端颜色控制码；stdout/stderr 各最多返回 12000 字符，发生截断时明确提示。
需要确认退出码的命令单独执行，避免后续命令掩盖失败。
命令跑完但退出码非零（测试未通过、git 冲突、rg 无匹配等）属于命令结果，不是工具故障：status 仍为 ok，data.command_failed=true 且 data.exit_code 为真实退出码，请读 stdout/stderr 判断下一步。
"""

BACKGROUND_PROCESS_DESCRIPTION = """\
启动、查询和停止常驻命令，适用于服务器、代理、watch 和开发服务器。
- 启动：action=start，提供 command；立即返回 process_id，保存它供后续使用。
- 查询：action=status，提供 process_id。
- 停止：action=stop，提供 process_id。

运行环境：
{environment}

返回实际 shell、shell_path、cwd、进程状态、exit_code 和日志路径。
"""


def _safe_decode(data: bytes) -> str:
    if not data:
        return ""
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _resolve_python(command: str) -> str:
    """Resolve leading python/python3 to the shared runtime."""
    cmd = command.strip()
    match = re.match(r"(?i)^python(?:3(?:\.\d+)?)?(?:\.exe)?(?=\s|$)", cmd)
    if match:
        python = str(shared_runtime.python_executable)
        quoted = "& '" + python.replace("'", "''") + "'" if shared_runtime.shell.name == "pwsh" else shlex.quote(python)
        return quoted + cmd[match.end():]
    return cmd


def _prepare_command(command: str) -> tuple[str, str | None]:
    """Prepare the shared runtime and multiline python -c commands."""
    shared_runtime.prepare_for_command(command)
    tmp_path = None
    stripped = command.strip()
    python_c = re.match(r"(?is)^python(?:3(?:\.\d+)?)?(?:\.exe)?\s+-c\s+", stripped)
    python_command = re.match(
        r"(?i)^python(?:3(?:\.\d+)?)?(?:\.exe)?(?=\s|$)", stripped
    )
    if python_c and "\n" in stripped:
        code = stripped[python_c.end():].strip()
        if (code.startswith('"') and code.endswith('"')) or (
            code.startswith("'") and code.endswith("'")
        ):
            code = code[1:-1]
        fd, tmp_path = tempfile.mkstemp(suffix=".py")
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(code)
        python = str(shared_runtime.python_executable)
        if shared_runtime.shell.name == "pwsh":
            command = "& '" + python.replace("'", "''") + "' '" + tmp_path.replace("'", "''") + "'"
        else:
            command = f"{shlex.quote(python)} {shlex.quote(tmp_path)}"
    elif python_command:
        command = command.replace("\r\n", " ").replace("\n", " ")
        command = _resolve_python(command)
    return command, tmp_path


def _popen_group_options() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _terminate_process_tree(process: subprocess.Popen, wait_seconds: float = 3.0) -> None:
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


def _communicate_after_stop(process: subprocess.Popen) -> tuple[bytes, bytes]:
    """Collect any remaining output without allowing cleanup to block forever."""
    try:
        return process.communicate(timeout=1.0)
    except subprocess.TimeoutExpired:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        return b"", b""


# Strip CSI (including color) and OSC (including terminal hyperlinks) escapes.
_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


def _shell_result(environment: dict[str, str], exit_code: int | None, stdout: bytes = b"", stderr: bytes = b"",
                  *, status: str = "ok", message: str = "", code: str = "", command_failed: bool = False) -> ToolResult:
    stdout_text = _ANSI_ESCAPE_RE.sub("", _safe_decode(stdout))
    stderr_text = _ANSI_ESCAPE_RE.sub("", _safe_decode(stderr))
    metadata = {
        **environment, "exit_code": exit_code,
        "stdout_truncated": len(stdout_text) > 12_000,
        "stderr_truncated": len(stderr_text) > 12_000,
        "stdout": stdout_text[:12_000], "stderr": stderr_text[:12_000],
    }
    if command_failed:
        # 命令跑完了但退出码非零：这是命令自身的结果，不是工具故障。
        # 状态保持 ok（不计入工具失败），退出码与失败标记进 data，界面单独展示。
        metadata["command_failed"] = True
    if code:
        metadata["code"] = code
    if message:
        metadata["message"] = message
    state = {"ok": "执行成功", "error": "执行失败", "cancelled": "已取消"}.get(status, status)
    if command_failed:
        state = "命令已执行，退出码非零"
    details = ([f"退出码: {exit_code}"] if exit_code is not None else []) + ([code] if code else [])
    sections = [state + (f"（{'；'.join(details)}）" if details else "")]
    if message:
        sections.append(message)
    for label, field in (("标准输出", "stdout"), ("标准错误", "stderr")):
        if metadata[field]:
            sections.append(f"{label}:\n{metadata[field]}")
        if metadata[f"{field}_truncated"]:
            sections.append(f"[{label}已截断，仅显示前 12000 字符]")
    if not stdout_text and not stderr_text and not message and status == "ok" and not command_failed:
        sections.append("无输出。")
    return ToolResult("\n".join(sections), status=status, data=metadata)


def _run_shell(
    command: str,
    timeout: int = 30,
    context: dict[str, Any] | None = None,
) -> ToolResult:
    """Run a foreground command that is expected to exit."""
    environment = shared_runtime.shell.environment(get_work_dir((context or {}).get("project")))
    if not command.strip():
        return _shell_result(environment, None, status="error", message="command 不能为空。", code="INVALID_ARGUMENT")
    cancelled = (context or {}).get("cancelled") or {}
    if cancelled.get("value"):
        return _shell_result(environment, None, status="cancelled", message="命令已取消，未启动进程。")
    # Only guard high-confidence package-manager service scripts. Build/test/lint
    # scripts remain valid foreground commands and are intentionally untouched.
    long_running_script = re.search(
        r"(?ix)(?:^|[;&|]\s*)"
        r"(?:npm|yarn|pnpm|bun)\s+(?:run\s+)?"
        r"(?:dev|local|start|serve|watch|preview)\b",
        command,
    )
    if long_running_script:
        return _shell_result(environment, None, status="error", code="BACKGROUND_COMMAND",
                             message="检测到常驻型启动命令，请用 manage_background_process(action=\"start\")，并保存 process_id。")
    tmp_path = None
    process: subprocess.Popen | None = None
    try:
        try:
            command, tmp_path = _prepare_command(command)
        except Exception as exc:
            return _shell_result(environment, None, status="error", message=f"运行环境准备失败: {exc}", code="RUNTIME_ERROR")

        if cancelled.get("value"):
            return _shell_result(environment, None, status="cancelled", message="命令已取消，未启动进程。")
        timeout = max(1, int(timeout))
        process = subprocess.Popen(
            shared_runtime.shell.argv(command),
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=environment["cwd"],
            env=shared_runtime.build_env(),
            **_popen_group_options(),
        )
        deadline = time.monotonic() + timeout

        while True:
            if cancelled.get("value"):
                _terminate_process_tree(process)
                stdout, stderr = _communicate_after_stop(process)
                return _shell_result(environment, process.returncode, stdout, stderr,
                                     status="cancelled", message="命令已停止。")

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_process_tree(process)
                stdout, stderr = _communicate_after_stop(process)
                return _shell_result(environment, process.returncode, stdout, stderr,
                                     status="error", message=f"命令超时 ({timeout}s)，已终止进程树。", code="TIMEOUT")

            try:
                stdout, stderr = process.communicate(timeout=min(0.25, remaining))
                break
            except subprocess.TimeoutExpired:
                continue

        return _shell_result(environment, process.returncode, stdout, stderr,
                             status="ok",
                             code="" if process.returncode == 0 else "COMMAND_FAILED",
                             command_failed=process.returncode != 0)
    except Exception as exc:
        if process is not None and process.poll() is None:
            _terminate_process_tree(process)
        return _shell_result(environment, process.returncode if process is not None else None,
                             status="error", message=f"执行失败: {exc}", code="EXECUTION_ERROR")
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


@dataclass
class _ManagedProcess:
    process_id: str
    owner_session_id: str
    owner_project_id: str
    command: str
    process: subprocess.Popen
    log_path: Path
    log_handler: RotatingFileHandler
    output_thread: threading.Thread
    started_at: float
    environment: dict[str, str]
    tmp_path: str | None = None
    log_closed: bool = False


class _CappedRotatingFileHandler(RotatingFileHandler):
    def __init__(self, *args, cleanup, **kwargs) -> None:
        self._cleanup = cleanup
        super().__init__(*args, **kwargs)

    def doRollover(self) -> None:
        super().doRollover()
        self._cleanup()


class BackgroundProcessManager:
    """Manage long-running processes started by the agent."""

    def __init__(self) -> None:
        self._items: dict[str, _ManagedProcess] = {}
        self._lock = threading.Lock()
        self._log_dir = USER_DATA_DIR / "background_processes"

    def _cleanup_logs(self) -> None:
        with self._lock:
            active_logs = {
                item.log_path for item in self._items.values()
                if not item.log_closed
            }
        cleanup_log_directory(
            self._log_dir,
            max_age_days=7,
            max_total_bytes=200 * MB,
            protected=active_logs,
        )

    def _close_resources(self, item: _ManagedProcess) -> None:
        if not item.log_closed:
            if item.output_thread.is_alive():
                item.output_thread.join(timeout=1.0)
            try:
                item.log_handler.close()
            except Exception:
                pass
            item.log_closed = True
        if item.tmp_path:
            try:
                os.unlink(item.tmp_path)
            except OSError:
                pass
            item.tmp_path = None

    def _get_owned(self, process_id: str, session_id: str) -> _ManagedProcess:
        with self._lock:
            item = self._items.get(process_id)
        if item is None:
            raise ValueError(f"未找到后台进程: {process_id}")
        if item.owner_session_id != session_id:
            raise ValueError("不能管理其他会话启动的后台进程")
        return item

    @staticmethod
    def _recent_output(path: Path, max_bytes: int = 8000) -> str:
        try:
            with open(path, "rb") as file:
                file.seek(0, os.SEEK_END)
                size = file.tell()
                file.seek(max(0, size - max_bytes))
                return _safe_decode(file.read())
        except OSError:
            return ""

    @staticmethod
    def _drain_output(pipe: BinaryIO, handler: RotatingFileHandler) -> None:
        record = logging.LogRecord("background", logging.INFO, "", 0, "", (), None)
        try:
            while chunk := pipe.read1(4096):
                text = chunk.decode("utf-8", errors="replace").rstrip("\r\n")
                if text:
                    record.msg = text
                    handler.handle(record)
        finally:
            pipe.close()

    def start(self, command: str, session_id: str, project=None) -> dict[str, Any]:
        prepared_command, tmp_path = _prepare_command(command)
        environment = shared_runtime.shell.environment(get_work_dir(project))
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_logs()
        process_id = f"proc_{uuid.uuid4().hex[:12]}"
        log_path = self._log_dir / f"{process_id}.log"
        log_handler = _CappedRotatingFileHandler(
            log_path,
            maxBytes=BACKGROUND_LOG_MAX_BYTES,
            backupCount=BACKGROUND_LOG_BACKUPS,
            encoding="utf-8",
            cleanup=self._cleanup_logs,
        )
        log_handler.setFormatter(logging.Formatter("%(message)s"))
        try:
            process = subprocess.Popen(
                shared_runtime.shell.argv(prepared_command),
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=environment["cwd"],
                env=shared_runtime.build_env(),
                **_popen_group_options(),
            )
        except Exception:
            log_handler.close()
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

        assert process.stdout is not None
        output_thread = threading.Thread(
            target=self._drain_output,
            args=(process.stdout, log_handler),
            name=f"background-log-{process_id}",
            daemon=True,
        )

        item = _ManagedProcess(
            process_id=process_id,
            owner_session_id=session_id,
            owner_project_id=getattr(project, "project_id", "default"),
            command=command,
            process=process,
            log_path=log_path,
            log_handler=log_handler,
            output_thread=output_thread,
            started_at=time.time(),
            environment=environment,
            tmp_path=tmp_path,
        )
        with self._lock:
            self._items[process_id] = item
        output_thread.start()

        time.sleep(0.15)
        return self.status(process_id, session_id)

    def status(self, process_id: str, session_id: str) -> dict[str, Any]:
        item = self._get_owned(process_id, session_id)
        exit_code = item.process.poll()
        if exit_code is not None:
            self._close_resources(item)
            self._cleanup_logs()
        return {
            **item.environment,
            "process_id": item.process_id,
            "pid": item.process.pid,
            "status": "running" if exit_code is None else "exited",
            "exit_code": exit_code,
            "command": item.command,
            "started_at": item.started_at,
            "log_file": str(item.log_path),
            "recent_output": self._recent_output(item.log_path),
        }

    def stop(self, process_id: str, session_id: str) -> dict[str, Any]:
        item = self._get_owned(process_id, session_id)
        _terminate_process_tree(item.process)
        exit_code = item.process.poll()
        self._close_resources(item)
        self._cleanup_logs()
        return {
            **item.environment,
            "process_id": item.process_id,
            "pid": item.process.pid,
            "status": "stopped",
            "exit_code": exit_code,
            "recent_output": self._recent_output(item.log_path),
        }

    def stop_all(self) -> None:
        with self._lock:
            items = list(self._items.values())
        for item in items:
            try:
                if item.process.poll() is None:
                    _terminate_process_tree(item.process)
            except Exception:
                pass
            finally:
                self._close_resources(item)
        self._cleanup_logs()

    def stop_project(self, project_id: str) -> None:
        with self._lock:
            items = [item for item in self._items.values() if item.owner_project_id == project_id]
        for item in items:
            try:
                if item.process.poll() is None:
                    _terminate_process_tree(item.process)
            finally:
                self._close_resources(item)


shared_background_processes = BackgroundProcessManager()


def _manage_background_process(
    action: str,
    command: str = "",
    process_id: str = "",
    context: dict[str, Any] | None = None,
) -> ToolResult:
    session_id = str((context or {}).get("session_id") or "")
    project = (context or {}).get("project")
    try:
        if action == "start":
            if not command.strip():
                return ToolResult.error("启动后台进程时必须提供 command", "INVALID_ARGUMENT")
            result = shared_background_processes.start(command, session_id, project)
        elif action == "status":
            if not process_id:
                return ToolResult.error("查询后台进程时必须提供 process_id", "INVALID_ARGUMENT")
            result = shared_background_processes.status(process_id, session_id)
        elif action == "stop":
            if not process_id:
                return ToolResult.error("停止后台进程时必须提供 process_id", "INVALID_ARGUMENT")
            result = shared_background_processes.stop(process_id, session_id)
        else:
            return ToolResult.error(f"不支持的 action: {action}", "INVALID_ARGUMENT")
        text = json.dumps(result, ensure_ascii=False, indent=2)
        if result.get("status") == "exited" and result.get("exit_code") != 0:
            # 进程正常跑完但退出码非零，与前台命令同类：保留输出，不当作工具故障
            return ToolResult(text, data={**result, "command_failed": True, "code": "COMMAND_FAILED"})
        return ToolResult(text, data=result)
    except Exception as exc:
        return ToolResult.error(f"后台进程管理失败: {exc}", "EXECUTION_ERROR")


def register_shell_tools(registry: ToolRegistry) -> None:
    environment = shared_runtime.describe_command_environment()
    registry.register(ToolDef(
        name="run_shell",
        description=RUN_SHELL_DESCRIPTION.format(environment=environment).strip(),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要执行的 shell 命令"},
                "timeout": {"type": "integer", "minimum": 1, "default": 30, "description": "超时秒数"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        handler=_run_shell,
    ))
    registry.register(ToolDef(
        name="manage_background_process",
        description=BACKGROUND_PROCESS_DESCRIPTION.format(environment=environment).strip(),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "status", "stop"],
                    "description": "启动、查询或停止后台进程",
                },
                "command": {
                    "type": "string",
                    "description": "action=start 时要启动的命令",
                },
                "process_id": {
                    "type": "string",
                    "description": "action=status/stop 时使用 start 返回的进程 ID",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        handler=_manage_background_process,
    ))
