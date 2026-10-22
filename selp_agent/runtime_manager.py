"""供命令工具和 Skill 共用的运行环境。"""

from __future__ import annotations

import hashlib
import locale
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Literal

from .config import USER_DATA_DIR
from .command_environment import ShellSpec, select_shell
from .logging_utils import get_logger


PYTHON_VERSION = "3.12.10"
NODE_VERSION = "22.17.0"
POWERSHELL_VERSION = "7.6.7"
# Official release checksums; keep these paired with the pinned version.
POWERSHELL_SHA256 = {
    "x64": "d2f952ebdbf24386cb8923553aa58e41a846db35a6155ea04c58142a4b16dbb7",
    "arm64": "119bd9221254ef3637523cb1990797618f5fd68848b57de40f12b561d743149e",
}
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
DEFAULT_MIRROR_PREFERENCE = "cn"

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
        self.python_dir = self.root / "python"
        self.node_dir = self.root / "node"
        self.cache_dir = self.root / "cache"
        self.node_global_dir = self.root / "node-global"
        self.logger = get_logger("selp_agent.runtime")
        self._install_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._install_thread: threading.Thread | None = None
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
        with self._install_lock:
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
            if self._install_thread and self._install_thread.is_alive():
                return False
            for target in targets:
                self._states[target] = {
                    "status": "installing",
                    "phase": "waiting",
                    "error": None,
                }
            self._install_thread = threading.Thread(
                target=self._install_targets_safely,
                args=(targets, force),
                name="shared-runtime-install",
                daemon=True,
            )
            self._install_thread.start()
        return True

    def _install_targets_safely(
        self, targets: list[RuntimeComponent], force: bool
    ) -> None:
        with self._install_lock:
            for component in targets:
                try:
                    self._install_component(component, force=force)
                except Exception as exc:
                    still_ready = self._component_ready(component)
                    self._set_state(
                        component,
                        status="ready" if still_ready else "error",
                        phase=None,
                        error=str(exc),
                    )
                    self.logger.warning("共享%s运行时安装失败: %s", component, exc)

    def _install_component(self, component: RuntimeComponent, force: bool) -> None:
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
            busy = bool(self._install_thread and self._install_thread.is_alive())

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
            return POWERSHELL_VERSION if self.shell.managed else None
        if component == "python":
            return os.environ.get("SELPA_RUNTIME_PYTHON_VERSION", PYTHON_VERSION)
        return os.environ.get("SELPA_RUNTIME_NODE_VERSION", NODE_VERSION)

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
        return self.python_executable.is_file() and self.pip_executable.is_file()

    def _node_ready(self) -> bool:
        npm = self.node_dir / ("npm.cmd" if os.name == "nt" else "bin/npm")
        npx = self.node_dir / ("npx.cmd" if os.name == "nt" else "bin/npx")
        return self.node_executable.is_file() and npm.is_file() and npx.is_file()

    @staticmethod
    def _windows_arch() -> tuple[str, str]:
        machine = platform.machine().lower()
        if machine in {"amd64", "x86_64"}:
            return "amd64", "x64"
        if machine in {"arm64", "aarch64"}:
            return "arm64", "arm64"
        raise RuntimeError(f"暂不支持的 Windows 架构: {machine}")

    def _require_windows(self) -> tuple[str, str]:
        if os.name != "nt":
            raise RuntimeError("当前内置共享运行时安装仅支持 Windows")
        return self._windows_arch()

    def _install_python(self) -> None:
        python_arch, _ = self._require_windows()
        version = os.environ.get("SELPA_RUNTIME_PYTHON_VERSION", PYTHON_VERSION)
        official_url = (
            f"https://www.python.org/ftp/python/{version}/"
            f"python-{version}-embed-{python_arch}.zip"
        )
        mirror_url = (
            f"https://mirrors.aliyun.com/python-release/windows/"
            f"python-{version}-embed-{python_arch}.zip"
        )
        urls = self._ordered_download_urls("SELPA_RUNTIME_PYTHON_URL", mirror_url, official_url)
        self.logger.info("开始安装共享 Python: version=%s", version)
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="python-install-", dir=self.root) as temp_name:
            temp = Path(temp_name)
            archive = temp / "python.zip"
            staged = temp / "python"
            get_pip = temp / "get-pip.py"
            self._set_phase("python", "downloading")
            self._download_with_fallback(urls, archive, "Python")
            self._set_phase("python", "extracting")
            self._extract_zip(archive, staged)
            self._enable_python_site(staged)
            self._set_phase("python", "installing")
            get_pip_url = os.environ.get("SELPA_RUNTIME_GET_PIP_URL", GET_PIP_URL)
            self._download_with_fallback([get_pip_url], get_pip, "get-pip.py")
            python = staged / "python.exe"
            result = subprocess.run(
                [str(python), str(get_pip), "--no-warn-script-location"],
                cwd=str(staged),
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip()
                raise RuntimeError(f"安装 pip 失败: {detail[-1000:]}")
            self._set_phase("python", "verifying")
            self._verify_commands([
                ("python.exe", [str(python), "--version"]),
                ("pip.exe", [str(staged / "Scripts" / "pip.exe"), "--version"]),
            ])
            self._replace_directory(staged, self.python_dir)
        self.logger.info("共享 Python 已安装: path=%s", self.python_executable)

    def _install_shell(self) -> None:
        shell = self.shell
        if not shell.managed:
            if not shell.executable.is_file():
                raise RuntimeError(f"系统缺少 {shell.executable}，请通过系统包管理器安装 {shell.name}")
            self._set_phase("shell", "verifying")
            self._verify_commands([(shell.name, [str(shell.executable), "--version"])])
            return
        _, arch = self._require_windows()
        name = f"PowerShell-{POWERSHELL_VERSION}-win-{arch}.zip"
        official_url = (
            f"https://github.com/PowerShell/PowerShell/releases/download/v{POWERSHELL_VERSION}/{name}"
        )
        mirror_url = (
            "https://mirror.nju.edu.cn/github-release/PowerShell/PowerShell/"
            f"v{POWERSHELL_VERSION}%20Release%20of%20PowerShell/{name}"
        )
        urls = self._ordered_download_urls(
            "SELPA_RUNTIME_POWERSHELL_URL", mirror_url, official_url,
        )
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="shell-install-", dir=self.root) as temp_name:
            temp = Path(temp_name)
            archive, staged = temp / name, temp / "powershell"
            self._set_phase("shell", "downloading")
            self._download_with_fallback(urls, archive, "PowerShell")
            with archive.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest != POWERSHELL_SHA256[arch]:
                raise RuntimeError("PowerShell 压缩包 SHA256 校验失败")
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
        _, node_arch = self._require_windows()
        version = os.environ.get("SELPA_RUNTIME_NODE_VERSION", NODE_VERSION)
        archive_name = f"node-v{version}-win-{node_arch}.zip"
        official_url = f"https://nodejs.org/dist/v{version}/{archive_name}"
        mirror_url = f"https://npmmirror.com/mirrors/node/v{version}/{archive_name}"
        urls = self._ordered_download_urls("SELPA_RUNTIME_NODE_URL", mirror_url, official_url)
        self.logger.info("开始安装共享 Node.js: version=%s", version)
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="node-install-", dir=self.root) as temp_name:
            temp = Path(temp_name)
            archive = temp / "node.zip"
            extracted = temp / "extracted"
            self._set_phase("node", "downloading")
            self._download_with_fallback(urls, archive, "Node.js")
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
    def _ordered_download_urls(env_name: str, mirror_url: str, official_url: str) -> list[str]:
        """Return custom URL first, otherwise prefer the configured mirror order."""
        custom_url = os.environ.get(env_name, "").strip()
        if custom_url:
            return [custom_url]
        preference = os.environ.get("SELPA_RUNTIME_MIRROR", DEFAULT_MIRROR_PREFERENCE).lower()
        if preference in {"official", "global", "none", "off"}:
            return [official_url, mirror_url]
        return [mirror_url, official_url]

    def _download_with_fallback(
        self, urls: list[str], destination: Path, component: str,
    ) -> None:
        errors: list[str] = []
        for index, url in enumerate(urls):
            try:
                self.logger.info(
                    "下载%s: source=%s/%s url=%s",
                    component, index + 1, len(urls), url,
                )
                self._download(url, destination)
                return
            except Exception as exc:
                errors.append(f"{url}: {exc}")
                self.logger.warning("下载%s失败，将尝试下一个地址: %s", component, exc)
        detail = " | ".join(errors)
        raise RuntimeError(f"下载{component}失败: {detail}")

    @staticmethod
    def _download(url: str, destination: Path) -> None:
        request = urllib.request.Request(url, headers={"User-Agent": "Selp-Agent/0.1"})
        deadline = time.monotonic() + 600
        with urllib.request.urlopen(request, timeout=45) as response:
            with destination.open("wb") as output:
                read = getattr(response, "read1", response.read)
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("运行时下载超过 10 分钟，请检查网络后重试")
                    chunk = read(64 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)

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
                capture_output=True,
                timeout=30,
            )
            if result.returncode != 0:
                detail = cls._decode_process_output(result.stderr or result.stdout)
                raise RuntimeError(f"运行时验证失败: {display_name}: {detail[-500:]}")

    def _replace_directory(self, source: Path, destination: Path) -> None:
        # Validate all move/delete targets before replacing a managed runtime.
        source, destination = source.resolve(), destination.resolve()
        for target in (source, destination):
            if target == self.root or not target.is_relative_to(self.root):
                raise RuntimeError(f"运行时替换路径超出运行环境目录: {target}")
        backup = destination.with_name(f".{destination.name}-backup-{uuid.uuid4().hex}")
        had_destination = destination.exists()
        if had_destination:
            destination.rename(backup)
        try:
            shutil.move(str(source), str(destination))
        except Exception:
            if destination.exists():
                shutil.rmtree(destination)
            if had_destination and backup.exists():
                backup.rename(destination)
            raise
        if backup.exists():
            shutil.rmtree(backup)


shared_runtime = SharedRuntimeManager()
