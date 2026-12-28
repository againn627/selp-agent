"""供命令工具和 Skill 共用的运行环境。"""

from __future__ import annotations

import locale
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Literal

from .config import USER_DATA_DIR
from .command_environment import ShellSpec, select_shell
from .logging_utils import get_logger
from .process_utils import popen_group_options
from .runtime_assets import BUILD_CACHE, NODE_VERSION, POWERSHELL_VERSION, PYTHON_VERSION, windows_assets


_PYTHON_COMMAND_RE = re.compile(
    r"(?i)(?:^|[\s;&|])(python(?:3(?:\.\d+)?)?|pip(?:3(?:\.\d+)?)?)(?:\.exe)?(?=\s|$)"
)
_NODE_COMMAND_RE = re.compile(r"(?i)(?:^|[\s;&|])(node|npm|npx)(?:\.exe|\.cmd)?(?=\s|$)")

RuntimeComponent = Literal["python", "node", "shell"]
RUNTIME_COMPONENTS: tuple[RuntimeComponent, ...] = ("shell", "python", "node")
VerificationCommand = tuple[str, list[str]]


COMMAND_ENVIRONMENT_TEMPLATE = """\
{shell}

共享 Python：{python}（含 pip）。
共享 Node.js：{node}（含 npm/npx）。
执行前会检查并准备 Shell；命令直接使用 python/pip 或 node/npm/npx 时，还会按需准备对应共享运行时。
已就绪的共享运行时优先加入 PATH；以 python/python3 开头的命令会显式使用上述共享 Python。
操作已有项目环境时，显式使用该项目解释器或命令的绝对路径。
"""


class SharedRuntimeManager:
    """按需安装并暴露一套应用级共享运行时。"""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or USER_DATA_DIR / "runtime").expanduser().resolve()
        self._pip_stamp = None
        self.python_dir = self.root / "python"
        self.node_dir = self.root / "node"
        self.cache_dir = self.root / "cache"
        self.node_global_dir = self.root / "node-global"
        self.logger = get_logger("selp_agent.runtime")
        # 每个组件一把锁：同一组件不会被重复安装，不同组件可并行安装。
        self._component_locks = {component: threading.Lock() for component in RUNTIME_COMPONENTS}
        self._state_lock = threading.Lock()
        self._install_threads: dict[RuntimeComponent, threading.Thread] = {}
        self._states: dict[RuntimeComponent, dict[str, str | None]] = {
            component: {"status": "not_installed", "phase": None, "error": None}
            for component in RUNTIME_COMPONENTS
        }

    @property
    def python_executable(self) -> Path:
        return self.python_dir / ("python.exe" if os.name == "nt" else "bin/python")

    @property
    def pip_executable(self) -> Path:
        return self.python_dir / ("Scripts/pip.exe" if os.name == "nt" else "bin/pip")

    @property
    def node_executable(self) -> Path:
        return self.node_dir / ("node.exe" if os.name == "nt" else "bin/node")

    @property
    def shell(self) -> ShellSpec:
        return select_shell(self.root)

    def describe_command_environment(self) -> str:
        """仅生成工具说明，不触发安装；就绪状态由 get_status 单独提供。"""
        return COMMAND_ENVIRONMENT_TEMPLATE.format(
            shell=self.shell.describe(), python=self.python_executable, node=self.node_executable,
        ).strip()

    def prepare_for_command(self, command: str) -> None:
        needs_python = bool(_PYTHON_COMMAND_RE.search(command))
        needs_node = bool(_NODE_COMMAND_RE.search(command))
        if (
            self._component_ready("shell")
            and (not needs_python or self._python_ready())
            and (not needs_node or self._node_ready())
        ):
            return
        # 各组件由自己的锁保护；未就绪的组件可并行安装。
        if not self._component_ready("shell"):
            self._install_component("shell", force=False)
        if needs_python and not self._python_ready():
            self._install_component("python", force=False)
        if needs_node and not self._node_ready():
            self._install_component("node", force=False)

    def start_background_install(self) -> None:
        if all(self._component_ready(component) for component in RUNTIME_COMPONENTS):
            return
        self.start_install("all")

    def start_install(self, component: RuntimeComponent | Literal["all"], force: bool = False) -> bool:
        """启动后台安装。已有安装任务运行时返回 False。"""
        targets = list(RUNTIME_COMPONENTS) if component == "all" else [component]
        with self._state_lock:
            if any(thread.is_alive() for thread in self._install_threads.values()):
                return False
            for target in targets:
                self._states[target] = {
                    "status": "installing",
                    "phase": "waiting",
                    "error": None,
                }
            # 每个组件一个线程，彼此独立并行；各自的临时目录与目标目录互不重叠。
            threads = {
                target: threading.Thread(
                    target=self._install_target_safely,
                    args=(target, force),
                    name=f"shared-runtime-install-{target}",
                    daemon=True,
                )
                for target in targets
            }
            self._install_threads = threads
            for thread in threads.values():
                thread.start()
        return True

    def _install_target_safely(self, component: RuntimeComponent, force: bool) -> None:
        try:
            self._install_component(component, force=force)
        except Exception as exc:
            # _install_component 已把失败写入状态；这里只记日志，不覆盖状态。
            self.logger.warning("共享%s运行时安装失败: %s", component, exc)

    def _install_component(self, component: RuntimeComponent, force: bool) -> None:
        with self._component_locks[component]:
            if not force and self._component_ready(component):
                self._set_state(component, status="ready", phase=None, error=None)
                return
            self._set_state(component, status="installing", phase="preparing", error=None)
            try:
                if component == "python":
                    self._install_python()
                elif component == "node":
                    self._install_node()
                else:
                    self._install_shell()
            except Exception as exc:
                still_ready = self._component_ready(component)
                self._set_state(
                    component,
                    status="ready" if still_ready else "error",
                    phase=None,
                    error=str(exc),
                )
                raise
            self._set_state(component, status="ready", phase=None, error=None)

    def get_status(self) -> dict[str, Any]:
        with self._state_lock:
            states = {key: value.copy() for key, value in self._states.items()}
            busy = any(thread.is_alive() for thread in self._install_threads.values())

        shell = self.shell
        names = {
            "python": "Python + pip", "node": "Node.js + npm/npx",
            "shell": "PowerShell 7" if shell.managed else f"系统 {shell.name}",
        }
        paths = {"python": self.python_executable, "node": self.node_executable, "shell": shell.executable}
        components = []
        for component in RUNTIME_COMPONENTS:
            state = states[component]
            ready = self._component_ready(component)
            if state["status"] not in {"installing", "error"}:
                state["status"] = "ready" if ready else "not_installed"
            # 组件当前可用时，上次失败的报错已无意义，不再展示。
            if state["status"] == "ready":
                state["error"] = None
            components.append({
                "id": component,
                "name": names[component],
                "status": state["status"],
                "phase": state["phase"],
                "version": self._target_version(component) if ready else None,
                "path": str(paths[component]),
                "managed": component != "shell" or shell.managed,
                "error": state["error"],
            })
        return {"root": str(self.root), "busy": busy, "components": components}

    def _set_state(
        self,
        component: RuntimeComponent,
        *,
        status: str,
        phase: str | None,
        error: str | None,
    ) -> None:
        with self._state_lock:
            self._states[component] = {"status": status, "phase": phase, "error": error}

    def _set_phase(self, component: RuntimeComponent, phase: str) -> None:
        with self._state_lock:
            self._states[component]["status"] = "installing"
            self._states[component]["phase"] = phase

    def _target_version(self, component: RuntimeComponent) -> str | None:
        if component == "shell":
            if not self.shell.managed:
                return None
            # 已有用户的版本可能与安装包内不同。
            version_file = self.shell.executable.parent / "pwsh.deps.json"
            if version_file.is_file():
                with version_file.open(encoding="utf-8-sig") as deps:
                    match = re.search(r'"pwsh/([0-9]+\.[0-9]+\.[0-9]+)', deps.read(4096))
                    if match:
                        return match[1]
            return None
        return PYTHON_VERSION if component == "python" else NODE_VERSION

    def _component_ready(self, component: RuntimeComponent) -> bool:
        if component == "shell":
            return self.shell.executable.is_file()
        return self._python_ready() if component == "python" else self._node_ready()

    def build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        path_entries: list[str] = []
        if self.shell.managed and self._component_ready("shell"):
            path_entries.append(str(self.shell.executable.parent))
        if self._python_ready():
            path_entries.extend([str(self.python_dir), str(self.python_dir / "Scripts")])
        if self._node_ready():
            path_entries.append(str(self.node_dir))
        if os.name == "nt":
            path_entries.append(str(self.node_global_dir))
        else:
            path_entries.append(str(self.node_global_dir / "bin"))

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.node_global_dir.mkdir(parents=True, exist_ok=True)
        env["PATH"] = os.pathsep.join(path_entries + [env.get("PATH", "")])
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PIP_CACHE_DIR"] = str(self.cache_dir / "pip")
        env["npm_config_cache"] = str(self.cache_dir / "npm")
        env["npm_config_prefix"] = str(self.node_global_dir)
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(self.cache_dir / "playwright")
        return env

    def _python_ready(self) -> bool:
        if not self.python_executable.is_file() or not self.pip_executable.is_file():
            return False
        if os.name != "nt":
            return True
        # 旧版 pip.exe 曾写入临时解释器路径，目录移动后文件存在却无法执行。
        try:
            stamp = self.pip_executable.stat().st_mtime_ns
            if stamp != self._pip_stamp:
                if str(self.python_executable).encode("utf-8") not in self.pip_executable.read_bytes():
                    return False
                self._pip_stamp = stamp
            return True
        except OSError:
            return False

    def _node_ready(self) -> bool:
        npm = self.node_dir / ("npm.cmd" if os.name == "nt" else "bin/npm")
        npx = self.node_dir / ("npx.cmd" if os.name == "nt" else "bin/npx")
        return self.node_executable.is_file() and npm.is_file() and npx.is_file()

    def _asset(self, component: RuntimeComponent, key: str | None = None) -> Path:
        if os.name != "nt":
            raise RuntimeError("当前内置共享运行时安装仅支持 Windows")
        if getattr(sys, "frozen", False):
            # 安装版与构建目标一致，即使运行在 ARM Windows 的 x64 模拟层也用内置包。
            asset = windows_assets("x64")[key or component]
            path = Path(sys._MEIPASS) / "runtimes" / asset.name
            if not asset.valid(path):
                raise RuntimeError(f"内置文件缺失或损坏，请重新安装 Selp Agent：{asset.name}")
            return path

        machine = platform.machine().lower()
        arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(machine, machine)
        asset = windows_assets(arch)[key or component]
        if asset.valid(BUILD_CACHE / asset.name):
            return BUILD_CACHE / asset.name
        self._set_phase(component, "downloading")
        return asset.prepare(self.cache_dir)

    def _install_python(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        if self.python_executable.is_file() and not self._python_ready():
            # 只修复失效的 pip 入口，不替换用户已有的第三方包。
            self._install_pip()
            return
        archive = self._asset("python")
        with tempfile.TemporaryDirectory(prefix="python-install-", dir=self.root) as temp_name:
            staged = Path(temp_name) / "python"
            self._set_phase("python", "extracting")
            self._extract_zip(archive, staged)
            self._enable_python_site(staged)
            # pip 启动器内嵌解释器绝对路径，必须在最终位置生成，验证失败则回滚。
            self._replace_directory(staged, self.python_dir, self._install_pip)

    def _install_pip(self) -> None:
        python = str(self.python_executable)
        if (self.python_dir / "Lib/site-packages/pip/__init__.py").is_file():
            # 沿用用户安装的 pip 版本，只重建 Scripts 下的启动器。
            args = ["-c", (
                "from pip._vendor.distlib.scripts import ScriptMaker\n"
                "maker = ScriptMaker(None, 'Scripts')\n"
                "maker.clobber = True\n"
                "maker.variants = {'', 'X', 'X.Y'}\n"
                "maker.make('pip = pip._internal.cli.main:main')"
            )]
        else:
            wheel = str(self._asset("python", "pip"))
            args = [
                "-c", "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
                "runpy.run_module('pip',run_name='__main__')", wheel,
                "--isolated", "--disable-pip-version-check", "install", "--no-index",
                "--ignore-installed", "--no-deps", "--no-cache-dir", "--no-warn-script-location", wheel,
            ]
        self._set_phase("python", "installing")
        result = subprocess.run(
            [python, "-B", *args], cwd=self.python_dir,
            env={**os.environ, "PIP_CONFIG_FILE": os.devnull},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
            **popen_group_options(),
        )
        if result.returncode:
            raise RuntimeError(f"安装 pip 失败: {self._decode_process_output(result.stderr or result.stdout)[-1000:]}")
        self._set_phase("python", "verifying")
        self._verify_commands([
            ("python.exe", [python, "--version"]),
            ("pip.exe", [str(self.pip_executable), "--version"]),
        ])

    def _install_shell(self) -> None:
        shell = self.shell
        if not shell.managed:
            if not shell.executable.is_file():
                raise RuntimeError(f"系统缺少 {shell.executable}，请通过系统包管理器安装 {shell.name}")
            self._set_phase("shell", "verifying")
            self._verify_commands([(shell.name, [str(shell.executable), "--version"])])
            return
        archive = self._asset("shell")
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="shell-install-", dir=self.root) as temp_name:
            staged = Path(temp_name) / "powershell"
            self._set_phase("shell", "extracting")
            self._extract_zip(archive, staged)
            self._set_phase("shell", "verifying")
            self._verify_commands([("PowerShell", [
                str(staged / "pwsh.exe"), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
                f"if ($PSVersionTable.PSVersion.ToString() -ne '{POWERSHELL_VERSION}') {{ exit 1 }}",
            ])])
            self._replace_directory(staged, shell.executable.parent)
        self.logger.info("共享 PowerShell 已安装: path=%s", shell.executable)

    def _install_node(self) -> None:
        archive = self._asset("node")
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="node-install-", dir=self.root) as temp_name:
            extracted = Path(temp_name) / "extracted"
            self._set_phase("node", "extracting")
            self._extract_zip(archive, extracted)
            candidates = [path.parent for path in extracted.rglob("node.exe")]
            if len(candidates) != 1:
                raise RuntimeError("Node.js 压缩包结构不符合预期")
            staged = candidates[0]
            self._set_phase("node", "verifying")
            self._verify_commands(self._node_verification_commands(staged))
            self._replace_directory(staged, self.node_dir)
        self.logger.info("共享 Node.js 已安装: path=%s", self.node_executable)

    @staticmethod
    def _extract_zip(archive: Path, destination: Path) -> None:
        destination.mkdir(parents=True, exist_ok=True)
        root = destination.resolve()
        with zipfile.ZipFile(archive) as zipped:
            for member in zipped.infolist():
                target = (destination / member.filename).resolve()
                try:
                    target.relative_to(root)
                except ValueError as exc:
                    raise RuntimeError("运行时压缩包包含不安全路径") from exc
            zipped.extractall(destination)

    @staticmethod
    def _enable_python_site(python_dir: Path) -> None:
        path_files = list(python_dir.glob("python*._pth"))
        if len(path_files) != 1:
            raise RuntimeError("Python embeddable 压缩包缺少 _pth 配置")
        path_file = path_files[0]
        content = path_file.read_text(encoding="utf-8")
        content = content.replace("#import site", "import site")
        path_file.write_text(content, encoding="utf-8")

    @staticmethod
    def _node_verification_commands(node_dir: Path) -> list[VerificationCommand]:
        node = node_dir / "node.exe"
        npm_bin = node_dir / "node_modules" / "npm" / "bin"
        return [
            ("node.exe", [str(node), "--version"]),
            ("npm.cmd", [str(node), str(npm_bin / "npm-cli.js"), "--version"]),
            ("npx.cmd", [str(node), str(npm_bin / "npx-cli.js"), "--version"]),
        ]

    @staticmethod
    def _decode_process_output(data: bytes) -> str:
        if not data:
            return ""
        encodings = ["utf-8", locale.getpreferredencoding(False)]
        for encoding in dict.fromkeys(encodings):
            try:
                return data.decode(encoding).strip()
            except (UnicodeDecodeError, LookupError):
                continue
        return data.decode("utf-8", errors="replace").strip()

    @classmethod
    def _verify_commands(cls, commands: list[VerificationCommand]) -> None:
        for display_name, command in commands:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
                **popen_group_options(),
            )
            if result.returncode != 0:
                detail = cls._decode_process_output(result.stderr or result.stdout)
                raise RuntimeError(f"运行时验证失败: {display_name}: {detail[-500:]}")

    @staticmethod
    def _retry_on_file_lock(operation, description: str):
        # Windows 上杀软/Defender 实时扫描或残留的 node.exe/python.exe 进程会
        # 短暂占用目录，使 rename/move/rmtree 抛 WinError 5 (PermissionError)。
        # 这类占用通常是瞬时的，短时退避重试即可成功；彻底失败时给出可操作提示。
        last_error: Exception | None = None
        for attempt in range(8):
            try:
                return operation()
            except PermissionError as exc:
                # WinError 5 拒绝访问、WinError 32 文件被占用，都是可重试的锁。
                if getattr(exc, "winerror", None) not in (5, 32, None):
                    raise
                last_error = exc
                time.sleep(min(2.0, 0.15 * (2 ** attempt)))
        raise RuntimeError(
            f"替换运行环境失败：{description} 持续被占用（{last_error}）。"
            "请关闭正在使用该运行时的程序（如残留的 node.exe/python.exe）"
            "或暂时退出杀毒软件后重试。"
        ) from last_error

    def _replace_directory(
        self, source: Path, destination: Path, after_move: Callable[[], None] | None = None,
    ) -> None:
        # Validate all move/delete targets before replacing a managed runtime.
        source, destination = source.resolve(), destination.resolve()
        for target in (source, destination):
            if target == self.root or not target.is_relative_to(self.root):
                raise RuntimeError(f"运行时替换路径超出运行环境目录: {target}")
        backup = destination.with_name(f".{destination.name}-backup-{uuid.uuid4().hex}")
        had_destination = destination.exists()
        if had_destination:
            self._retry_on_file_lock(
                lambda: destination.rename(backup), f"移动 {destination.name}"
            )
        try:
            self._retry_on_file_lock(
                lambda: shutil.move(str(source), str(destination)),
                f"安装 {destination.name}",
            )
            if after_move:
                after_move()
        except Exception:
            if destination.exists():
                self._retry_on_file_lock(
                    lambda: shutil.rmtree(destination),
                    f"清理 {destination.name}",
                )
            if had_destination and backup.exists():
                self._retry_on_file_lock(
                    lambda: backup.rename(destination), f"回滚 {destination.name}"
                )
            raise
        if backup.exists():
            self._retry_on_file_lock(
                lambda: shutil.rmtree(backup), f"清理旧版 {destination.name}"
            )


shared_runtime = SharedRuntimeManager()
