"""按能力注册的外部服务：配置、探测与启停。

设计约定：

* 一个「能力」（kind）对应前端一处固定 UI，例如 asr 对应输入框的麦克风按钮；
  tts 以后对应播报按钮。能力只能改代码扩展。
* 能力下的「服务实现」可以任意替换：本机进程、局域网服务、线上 API 都行。
  后端只认识 base_url / token / health_path / warmup_path / release_path /
  start_command / stop_command 这几项，不包含任何具体产品的接口细节。
* 一个能力只有一份生效配置（存 module_config，键为 ``service:<kind>``），
  因为前端那个按钮只可能指向一个实现。

start_command / stop_command 是可选的高级项，成对使用：线上 API 没有本机进程，
两项都留空；本机服务填上，就由这里托管启停。没用停止脚本也就没有停止能力，
界面上不会给一个点不动的按钮。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import USER_DATA_DIR
from .logging_utils import get_logger
from .process_utils import command_argv, popen_group_options, terminate_process_tree
from .runtime_manager import shared_runtime

@dataclass(frozen=True)
class Capability:
    """一个固定能力。kind 与前端 UI 槽位一一对应。"""

    kind: str
    title: str
    # 默认服务地址，仅作为表单占位与首次写入的初值
    default_base_url: str
    default_health_path: str = "/health"
    # 可选：POST 到这里就代表「可以干活了」（服务内部是加载模型还是预热都无所谓）
    default_warmup_path: str = ""
    # 可选：POST 到这里就代表「可以释放资源了」，由服务自己决定释放什么
    default_release_path: str = ""
    # 能力契约：给 Skill / 模型看的接口约定，不进界面
    contract: str = ""
    # 界面上的说明文案
    hint: str = ""
    fields_extra: dict[str, Any] = field(default_factory=dict)


CAPABILITIES: dict[str, Capability] = {
    "asr": Capability(
        kind="asr",
        title="语音输入",
        default_base_url="http://127.0.0.1:8765",
        default_health_path="/health",
        default_warmup_path="/v1/audio/warmup",
        default_release_path="/v1/audio/unload",
        hint="兼容 OpenAI 转录接口的服务，本机或线上均可",
        contract=(
            "POST {base_url}/v1/audio/transcriptions，multipart 字段 file（16 kHz 单声道 WAV），"
            "可选 language；鉴权 Authorization: Bearer {token}；返回 JSON 的 text 字段。"
            "健康检查 GET {base_url}{health_path}，令牌错误返回 401。"
            "可选加速：POST {base_url}{warmup_path} 预加载模型、POST {base_url}{release_path} 释放内存。"
        ),
    ),
    "tts": Capability(
        kind="tts",
        title="语音播报",
        default_base_url="http://127.0.0.1:8765",
        default_health_path="/health",
        default_warmup_path="/v1/tts/warmup",
        default_release_path="/v1/tts/unload",
        hint="文字转语音服务，默认与语音输入共用同一个本机服务",
        contract=(
            "POST {base_url}/v1/tts/speech，JSON 字段 text（必填）、sid（音色）、speed（语速），"
            "鉴权 Authorization: Bearer {token}；返回 audio/wav 二进制。"
            "健康检查 GET {base_url}{health_path}，令牌错误返回 401。"
            "可选加速：POST {base_url}{warmup_path} 预加载模型、POST {base_url}{release_path} 释放内存。"
        ),
    ),
}


# 所有能力共用的配置字段；不同能力只是默认值不同
CONFIG_FIELDS = (
    "base_url", "token", "health_path", "warmup_path", "release_path",
    "start_command", "stop_command", "timeout",
)
# 这些后缀的命令第一项是脚本文件，工作目录可以直接取脚本所在目录
_SCRIPT_SUFFIXES = (".bat", ".cmd", ".ps1", ".sh")

START_TIMEOUT_SECONDS = 15
STOP_TIMEOUT_SECONDS = 35
# 探测超时：本机/局域网服务正常几十毫秒就回，1 秒内的慢响应已不可用；
# 超时定大了，端口不通时每次探测都要等满，界面会像「点了没反应」。
PROBE_TIMEOUT = 0.8
# 停止脚本返回后再确认一次端口是否真的释放（脚本自己已等过），给个短窗口就行。
STOP_CONFIRM_SECONDS = 5
# 应用退出时最长给停止脚本多久：不能把退出流程卡太久，超时就按进程树结束。
SHUTDOWN_STOP_SECONDS = 8


def default_config(capability: Capability) -> dict[str, Any]:
    return {
        "base_url": capability.default_base_url,
        "token": "",
        "health_path": capability.default_health_path,
        "warmup_path": capability.default_warmup_path,
        "release_path": capability.default_release_path,
        "start_command": "",
        "stop_command": "",
        "timeout": 60,
    }


class ServiceProvider:
    """一个能力下当前生效的服务实现。"""

    def __init__(self, capability: Capability, config_store, config: dict[str, Any] | None = None):
        self.capability = capability
        self.config_store = config_store
        self.logger = get_logger(f"selp_agent.services.{capability.kind}")
        self._process: subprocess.Popen | None = None
        self._log_handle = None
        self._lock = threading.Lock()
        self._log_path = USER_DATA_DIR / "services" / f"{capability.kind}.log"
        self._defaults = default_config(capability)
        # 构造时直接读库，否则启停接口拿不到 start_command
        if config is None:
            config = config_store.get_module(self.module_key, self._defaults)
        self.config = {**self._defaults, **config}

    # ─── 配置 ────────────────────────────────────

    @property
    def module_key(self) -> str:
        return f"service:{self.capability.kind}"

    def load_config(self) -> dict[str, Any]:
        self.config = {**self._defaults, **self.config_store.get_module(self.module_key, self._defaults)}
        return self.config

    def save_config(self, values: dict[str, Any]) -> dict[str, Any]:
        cleaned = {key: value for key, value in values.items() if key in CONFIG_FIELDS}
        self.config_store.set_module(self.module_key, cleaned)
        # 必须重新读带默认值的完整配置，否则只改部分字段时其余字段丢失
        self.config = {**self._defaults, **self.config_store.get_module(self.module_key, self._defaults)}
        return self.config

    def _base_url(self) -> str:
        return str(self.config.get("base_url") or "").strip() or self._defaults["base_url"]

    def _health_path(self) -> str:
        return str(self.config.get("health_path") or "").strip()

    def _start_command(self) -> str:
        return str(self.config.get("start_command") or "").strip()

    def _stop_command(self) -> str:
        return str(self.config.get("stop_command") or "").strip()

    def _path_field(self, key: str) -> str:
        """取可选路径字段，统一补前导斜杠。"""
        value = str(self.config.get(key) or "").strip()
        if value and not value.startswith("/"):
            value = "/" + value
        return value

    def _cwd(self, command: str) -> Path:
        """启停命令的工作目录：命令第一项是脚本时就是脚本所在目录。

        脚本自己管自己的运行目录（asr 的 start-server.bat 第一行就 cd 到项目根），
        路径已经写在命令里，不需要再单独配一个工作目录。直接跑解释器的命令
        得不到有意义的目录，回落到用户目录；这种需求应包成脚本再填进命令。
        """
        target = ((command_argv(command) or [""])[0])
        if target:
            path = Path(target).expanduser()
            if path.suffix.lower() in _SCRIPT_SUFFIXES and path.is_file():
                return path.parent
        return Path.home()

    def describe(self) -> dict[str, Any]:
        """给界面和 Skill 用的能力描述。"""
        return {
            "kind": self.capability.kind,
            "title": self.capability.title,
            "hint": self.capability.hint,
            "contract": self.capability.contract,
            "config_fields": list(CONFIG_FIELDS),
        }

    def _request(self, method: str, path: str, payload: bytes | None = None,
                 timeout: float = 3.0, content_type: str = "application/json") -> tuple[int, str]:
        """发请求并返回 (状态码, 文本)。连接失败抛 OSError/URLError，HTTP 错误码正常返回。"""
        url = self._base_url().rstrip("/") + path
        request = urllib.request.Request(url, data=payload, method=method)
        token = str(self.config.get("token") or "")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        if payload is not None:
            request.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def probe(self) -> dict[str, Any]:
        """探测服务；只认通用结果，不解释具体产品的字段。

        reachable  地址能连上（任何 HTTP 响应都算）
        authorized 没有因令牌被拒
        healthy    配置了 health_path 时返回 2xx；没配则可达即健康
        detail     原始响应，交给调用方自行解释

        超时给得短（PROBE_TIMEOUT）：这是本机/局域网的即时判断，
        窗口上那个循环每 15 秒跑一次，卡 2 秒会让「点了没反应」变成常态。
        """
        info: dict[str, Any] = {
            "reachable": False, "authorized": False, "healthy": False,
            "detail": {}, "error": "",
        }
        path = self._health_path()
        try:
            status, body = self._request("GET", path, timeout=PROBE_TIMEOUT)
        except (urllib.error.URLError, TimeoutError, OSError):
            return info
        except Exception as exc:  # 探测失败一律降级为离线
            return {**info, "error": str(exc)}

        info["reachable"] = True
        if status in (401, 403):
            return {**info, "error": "服务拒绝访问，请检查访问令牌"}
        info["authorized"] = True
        try:
            data = json.loads(body) if body.strip() else {}
        except ValueError:
            data = {}
        info["detail"] = data if isinstance(data, dict) else {"body": str(data)[:200]}
        if not path:
            info["healthy"] = True
            return info
        info["healthy"] = 200 <= status < 300
        if not info["healthy"]:
            info["error"] = f"健康检查返回 {status}"
        return info

    def probe_with(self, overrides: dict[str, Any]) -> dict[str, Any]:
        """用临时配置探测（界面上还没保存的值），不落库、不改生效配置。"""
        values = {key: value for key, value in overrides.items() if key in CONFIG_FIELDS}
        if not values:
            return self.status()
        clone = ServiceProvider(self.capability, self.config_store, config={**self.config, **values})
        return clone.status()

    def status(self, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        """当前状态。传入 detail 则复用户已探测过的结果，避免重复等超时。"""
        detail = detail if detail is not None else self.probe()
        process_alive = bool(self._process and self._process.poll() is None)
        return {
            **detail,
            **self.describe(),
            "base_url": self._base_url(),
            "health_path": self._health_path(),
            "warmup_path": self._path_field("warmup_path"),
            "release_path": self._path_field("release_path"),
            "start_command": self._start_command(),
            "stop_command": self._stop_command(),
            "can_start": bool(self._start_command()),
            "can_stop": bool(self._stop_command()),
            "process_alive": process_alive,
            "log_file": str(self._log_path),
        }

    # ─── 可选动作（预热 / 释放）───────────────────

    def _post_action(self, path: str, timeout: float) -> dict[str, Any]:
        """POST 一个可选动作（预热/释放）。失败不影响主流程，调用方自己决定要不要报。"""
        if not path:
            return {"ok": False, "error": "服务未提供该接口"}
        try:
            status, body = self._request("POST", path, payload=b"", timeout=timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return {"ok": False, "error": f"连不上服务：{exc}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if not 200 <= status < 300:
            return {"ok": False, "status": status, "error": body[:200] or f"返回 {status}"}
        try:
            data = json.loads(body) if body.strip() else {}
        except ValueError:
            data = {}
        return {"ok": True, "status": status, "detail": data if isinstance(data, dict) else {}}

    def warmup(self) -> dict[str, Any]:
        """让服务准备好干活（加载模型等）。耗时与服务实现相关，因此给宽裕的超时。"""
        return self._post_action(self._path_field("warmup_path"), timeout=120.0)

    def release(self) -> dict[str, Any]:
        """让服务释放占用的资源（卸模型等），进程本身保留。"""
        return self._post_action(self._path_field("release_path"), timeout=30.0)

    # ─── 进程 ────────────────────────────────────

    def _spawn(self, command: str) -> subprocess.Popen:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        cwd = self._cwd(command)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        # 不含 shell 语法的单条命令直接按 argv 启动，让用户可以用引号包任任带空格的路径；
        # 带管道/重定向等语法的才交给 shell 解释。
        argv = command_argv(command)
        if argv is None:
            # 命令走共享 shell 执行，和后台进程工具保持一致；首次使用会按需安装 shell
            shared_runtime.prepare_for_command(command)
            argv = shared_runtime.shell.argv(command)
        log = open(self._log_path, "ab")
        self._log_handle = log
        try:
            return subprocess.Popen(
                argv,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=str(cwd),
                env=env,
                **popen_group_options(),
            )
        except Exception:
            log.close()
            self._log_handle = None
            raise

    def _close_log(self) -> None:
        handle, self._log_handle = self._log_handle, None
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass

    def _recent_log(self, max_bytes: int = 2000) -> str:
        try:
            with open(self._log_path, "rb") as file:
                file.seek(0, os.SEEK_END)
                size = file.tell()
                file.seek(max(0, size - max_bytes))
                return file.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""

    def start(self) -> dict[str, Any]:
        with self._lock:
            current = self.probe()
            if current.get("reachable"):
                return {**self.status(current), "started": False, "message": "服务已在运行"}
            command = self._start_command()
            if not command:
                raise ValueError("没有配置启动命令：这个服务需要你在外部启动，或在高级设置里填写启动命令")
            self._process = self._spawn(command)
            self.logger.info("服务已启动: kind=%s pid=%s", self.capability.kind, self._process.pid)

        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._process and self._process.poll() is not None:
                tail = self._recent_log()
                raise ValueError("启动后立即退出" + (f"：{tail}" if tail else "，请检查启动命令"))
            current = self.probe()
            if current.get("reachable"):
                return {**self.status(current), "started": True, "message": "服务已就绪"}
            time.sleep(0.2)
        raise ValueError(f"服务 {START_TIMEOUT_SECONDS} 秒内未就绪，请查看日志 {self._log_path}")

    # ─── 停止 ────────────────────────────────────

    def _run_script(self, command: str, timeout: float | None = None) -> tuple[int, str]:
        """执行启停脚本，返回 (退出码, 输出尾部)。走 shell 是因为要支持 .bat。"""
        cwd = self._cwd(command)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        argv = command_argv(command)
        # 脚本被改名或路径写错时直接说清是哪一条；否则只会在 shell 里报一句没上下文的错误。
        # 路径要从解析出的首项取，不能取 argv[-1]：走 shell 后那里是 base64 指令串。
        target = (argv or [""])[0]
        if target.lower().endswith((".bat", ".cmd")) and not Path(target).expanduser().is_file():
            raise ValueError(f"命令里的脚本不存在：{target}")
        if argv is None:
            # 进了 shell 就得用 & 调用：pwsh 把裸的 ".bat" 当字符串表达式，只会把路径打印出来
            shared_runtime.prepare_for_command(command)
            if command.lstrip().startswith('"'):
                command = "& " + command
            argv = shared_runtime.shell.argv(command)
        limit = STOP_TIMEOUT_SECONDS if timeout is None else timeout
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                cwd=str(cwd),
                env=env,
                timeout=limit,
                **popen_group_options(),
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError(f"停止命令 {limit} 秒未执行完") from exc
        output = (completed.stdout or b"").decode("utf-8", "replace")
        output += (completed.stderr or b"").decode("utf-8", "replace")
        return completed.returncode, output.strip()[-800:]

    def stop(self) -> dict[str, Any]:
        """停止只走服务自带的停止脚本；没提供就明确告知，不做 PID 猜谜。"""
        with self._lock:
            current = self.probe()
            if not current.get("reachable"):
                self._close_log()
                self._process = None
                return {**self.status(current), "stopped": True, "message": "服务未在运行"}
            command = self._stop_command()
            if not command:
                return {**self.status(current), "stopped": False,
                        "message": "该服务没有提供停止命令，请在高级设置里填写"}
            code, output = self._run_script(command)
            self.logger.info("执行停止命令: kind=%s code=%s", self.capability.kind, code)
            if code != 0:
                tail = output.splitlines()[-1] if output else f"退出码 {code}"
                raise ValueError(f"停止命令执行失败：{tail}")

        # 脚本返回不代表端口已经关了，等它真的下线再报成功。
        # 脚本自己已经等过一轮，这里只补一个短窗口，避免重复等待。
        deadline = time.monotonic() + STOP_CONFIRM_SECONDS
        while time.monotonic() < deadline:
            current = self.probe()
            if not current.get("reachable"):
                self._close_log()
                self._process = None
                return {**self.status(current), "stopped": True, "message": "服务已停止"}
            time.sleep(0.2)
        raise ValueError("停止命令已执行，但服务仍在运行，请查看服务日志")

    def shutdown(self) -> None:
        """应用退出时调用：优先让服务自己优雅退出，但不容忍长达 35s 的等待。"""
        with self._lock:
            process, self._process = self._process, None
            command = self._stop_command()
        if command and self.probe().get("reachable"):
            try:
                self._run_script(command, timeout=SHUTDOWN_STOP_SECONDS)
            except Exception:
                self.logger.exception("退出时停止服务失败: kind=%s", self.capability.kind)
        if process and process.poll() is None:
            terminate_process_tree(process)
        self._close_log()


class ServiceRegistry:
    """所有能力的能力表与当前生效实现。"""

    def __init__(self, config_store, capabilities: dict[str, Capability] | None = None):
        self.config_store = config_store
        self.capabilities = capabilities or CAPABILITIES
        self.providers: dict[str, ServiceProvider] = {
            kind: ServiceProvider(capability, config_store)
            for kind, capability in self.capabilities.items()
        }

    def get(self, kind: str) -> ServiceProvider:
        provider = self.providers.get(kind)
        if provider is None:
            raise KeyError(f"没有这个能力: {kind}")
        return provider

    def describe_all(self) -> list[dict[str, Any]]:
        return [provider.describe() for provider in self.providers.values()]

    def shutdown(self) -> None:
        for provider in self.providers.values():
            provider.shutdown()
