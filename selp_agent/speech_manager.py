"""语音服务的安装/卸载管理。

设计要点：

* 语音服务是一个独立进程、自带一份 Python 运行时，运行时/依赖/模型都放在
  ``USER_DATA_DIR/speech`` 下，不进安装包、不碰系统 Python。
* 安装是长耗时任务（下载约 1.2GB），走后台线程 + 阶段状态，前端轮询 ``status``。
* 真正的下载/解压逻辑复用 ``speech_service`` 里已验证的代码（runtime / download /
  download_tts），这里只负责编排、环境变量注入和状态上报。
* 卸载只删模型（保留运行时和依赖），重装时省掉 220MB 运行时下载。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from .config import USER_DATA_DIR
from .logging_utils import get_logger
from .process_utils import popen_group_options, terminate_process_tree

logger = get_logger("selp_agent.speech")

# 语音服务源码目录（随包分发，只读）。打包后由 PyInstaller datas 放到 _internal/speech_service。
def _find_source_root() -> Path:
    if getattr(sys, "frozen", False):
        # PyInstaller onedir：datas 落在 _internal/speech_service。
        # 同时兼容 _MEIPASS 指向 _internal 或 exe 目录两种布局。
        bases = [
            Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)),
            Path(sys.executable).parent,
        ]
        for base in bases:
            if (base / "speech_service" / "__main__.py").is_file():
                return base  # sys.path 用这个父目录，import speech_service
        return bases[0]
    return Path(__file__).resolve().parent.parent  # 仓库根


DATA_DIR = USER_DATA_DIR / "speech"
SOURCE_ROOT = _find_source_root()
LOG_PATH = DATA_DIR / "install.log"
SERVER_LOG_PATH = DATA_DIR / "server.log"
# 语音服务固定监听本机 8765；桌面直连和手机后端代理都用这个地址。
SPEECH_HOST = "127.0.0.1"
SPEECH_PORT = 8765
SPEECH_BASE_URL = f"http://{SPEECH_HOST}:{SPEECH_PORT}"

# pip 镜像：与 selp-asr 一致，清华优先、失败换官方
PIP_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
PIP_HOST = "pypi.tuna.tsinghua.edu.cn"


class SpeechManager:
    """语音运行时的安装状态机（进程内单例）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "status": "not_installed",  # not_installed | installing | ready | error
            "phase": None,              # runtime | deps | models | done
            "error": None,
        }
        self._probe_cache: tuple[float, tuple[bool, bool, bool]] | None = None
        self._process: subprocess.Popen | None = None
        self._proc_lock = threading.Lock()
        self._log_handle = None

    # ---------- 环境 ----------

    def _env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["SELP_SPEECH_DATA_DIR"] = str(DATA_DIR)
        env["PYTHONIOENCODING"] = "utf-8"
        env["ASR_HOST"] = SPEECH_HOST
        env["ASR_PORT"] = str(SPEECH_PORT)
        return env

    def _code(self, body: str) -> list[str]:
        """在语音源码根目录上下文里执行一段 Python（用目标运行时）。"""
        return [
            "-c",
            "import sys;sys.path.insert(0,%r);%s" % (str(SOURCE_ROOT), body),
        ]

    # ---------- 状态探测 ----------

    def _runtime_python(self) -> Path:
        return DATA_DIR / "runtime" / "python" / ("python.exe" if os.name == "nt" else "bin/python3")

    def _asr_model_ready(self) -> bool:
        # 模型完整性交给 speech_service.download.verify_model_dir 判断，避免重复字节数清单
        code = (
            "from speech_service.download import verify_model_dir;"
            "from speech_service.paths import model_dir;"
            "import sys;sys.exit(0 if not verify_model_dir(model_dir()) else 1)"
        )
        py = self._runtime_python()
        if not py.exists():
            return False
        try:
            proc = subprocess.run(
                [str(py), "-c", "import sys;sys.path.insert(0,%r);%s" % (str(SOURCE_ROOT), code)],
                env=self._env(), cwd=str(SOURCE_ROOT),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
            )
            return proc.returncode == 0
        except Exception:
            return False

    def _deps_ready(self, py: Path) -> bool:
        if not py.exists():
            return False
        code = (
            "import importlib.util as u;"
            "print(all(u.find_spec(m) for m in "
            "['sherpa_onnx','numpy','fastapi','uvicorn','multipart','soundfile'])))"
        )
        try:
            proc = subprocess.run(
                [str(py), "-c", code], env=self._env(),
                capture_output=True, text=True, timeout=30,
            )
            return proc.returncode == 0 and proc.stdout.strip().endswith("True")
        except Exception:
            return False

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            state = dict(self._state)
            busy = self._thread is not None and self._thread.is_alive()

        py = self._runtime_python()
        # 空闲时按真实文件状态校准，避免安装中断后状态停留在 installing。
        # 探测要起子进程，加 5 秒缓存，避免前端轮询反复开销。
        if not busy and state["status"] != "installing":
            now = time.monotonic()
            if self._probe_cache and now - self._probe_cache[0] < 5:
                runtime_ready, deps_ready, model_ready = self._probe_cache[1]
            else:
                runtime_ready = py.exists()
                deps_ready = self._deps_ready(py) if runtime_ready else False
                model_ready = self._asr_model_ready() if deps_ready else False
                self._probe_cache = (now, (runtime_ready, deps_ready, model_ready))
            if runtime_ready and deps_ready and model_ready:
                state["status"] = "ready"
                state["phase"] = "done"
                state["error"] = None
            elif state["status"] == "ready":
                # 之前 ready 但现在文件不全（用户删了模型）
                state["status"] = "not_installed"
                state["phase"] = None
        state["busy"] = busy
        state["data_dir"] = str(DATA_DIR)
        state["log_file"] = str(LOG_PATH)
        return state

    # ---------- 安装 ----------

    def start_install(self, force: bool = False) -> bool:
        """启动后台安装；已有任务在跑返回 False。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._state = {"status": "installing", "phase": "runtime", "error": None}
            self._thread = threading.Thread(
                target=self._install_safely, args=(force,), name="speech-install", daemon=True
            )
            self._thread.start()
            return True

    def _set(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def _install_safely(self, force: bool) -> None:
        try:
            self._do_install(force)
            self._set(status="ready", phase="done", error=None)
            logger.info("语音服务安装完成")
        except Exception as exc:
            logger.warning("语音服务安装失败: %s", exc)
            self._set(status="error", phase=None, error=str(exc))

    def _run(self, argv: list[str], timeout: int = 1800) -> None:
        """跑一步安装命令，输出追加到 install.log；非零退出抛异常。"""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        env = self._env()
        with LOG_PATH.open("ab") as log:
            log.write(("\n===== %s =====\n" % " ".join(argv[:4])).encode("utf-8", "replace"))
            log.flush()
            proc = subprocess.run(
                argv, env=env, cwd=str(SOURCE_ROOT),
                stdout=log, stderr=subprocess.STDOUT, timeout=timeout,
            )
        if proc.returncode != 0:
            raise RuntimeError("安装步骤失败（%s），详见 %s" % (" ".join(argv[:3]), LOG_PATH))

    def _do_install(self, force: bool) -> None:
        py = self._runtime_python()

        # 1) 自带 Python 运行时
        self._set(phase="runtime")
        if force or not py.exists():
            self._run([sys.executable, *self._code(
                "from speech_service import runtime;runtime.ensure(verbose=True)"
            )])
        if not py.exists():
            raise RuntimeError("Python 运行时未就位，详见 %s" % LOG_PATH)

        # 2) pip 依赖（清华镜像优先，失败换官方）
        self._set(phase="deps")
        if force or not self._deps_ready(py):
            req = SOURCE_ROOT / "speech_service" / "requirements.txt"
            base = [str(py), "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-input", "--no-warn-script-location", "-q", "-r", str(req)]
            ok = False
            for extra in (["-i", PIP_INDEX, "--trusted-host", PIP_HOST], []):
                try:
                    self._run([*base, *extra], timeout=900)
                    ok = True
                    break
                except RuntimeError:
                    continue
            if not ok:
                raise RuntimeError("语音依赖安装失败，详见 %s" % LOG_PATH)

        # 3) 模型：ASR（必需）+ VAD + TTS（尽力，失败不阻塞）
        self._set(phase="models")
        body = (
            "from speech_service.config import load_config;"
            "from speech_service.download import ensure_model,ensure_vad;"
            "from speech_service.download_tts import ensure_tts;"
            "from speech_service.paths import model_dir,vad_model_path;"
            "ok=ensure_model(model_dir(),quiet=True);"
            "ensure_vad(vad_model_path()) if ok else None;"
            "ensure_tts(quiet=True);"  # TTS 失败不影响 ASR，ensure_tts 内部已降级
            "import sys;sys.exit(0 if ok else 1)"
        )
        self._run([str(py), *self._code(body)], timeout=3600)

    # ---------- 卸载 ----------

    def uninstall_models(self) -> dict[str, Any]:
        """只删模型，保留运行时和依赖；运行的语音进程需先停止。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return {"ok": False, "error": "安装任务正在进行，请稍后再试"}
        removed: list[str] = []
        for rel in (
            "models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25",
            "models/matcha-icefall-zh-baker",
            "models/vocos-22khz-univ.onnx",
            "models/silero_vad.onnx",
        ):
            target = DATA_DIR / rel
            if target.exists():
                shutil.rmtree(target, ignore_errors=True) if target.is_dir() else target.unlink()
                removed.append(rel)
        self._set(status="not_installed", phase=None, error=None)
        return {"ok": True, "removed": removed}

    # ---------- 进程管理 ----------

    def _reachable(self, timeout: float = 0.8) -> bool:
        try:
            with urllib.request.urlopen(f"{SPEECH_BASE_URL}/health", timeout=timeout) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False

    def process_status(self) -> dict[str, Any]:
        with self._proc_lock:
            alive = bool(self._process and self._process.poll() is None)
            pid = self._process.pid if alive else None
        return {
            "running": self._reachable(),
            "process_alive": alive,
            "pid": pid,
            "base_url": SPEECH_BASE_URL,
            "log_file": str(SERVER_LOG_PATH),
        }

    def start(self) -> dict[str, Any]:
        """启动语音服务进程（需先安装完成）。幂等。"""
        if self._reachable():
            return {"ok": True, "started": False, "message": "语音服务已在运行", **self.process_status()}
        st = self.get_status()
        if st.get("status") != "ready":
            raise RuntimeError("语音服务尚未安装完成，请先在设置 → 语音 里安装")
        py = self._runtime_python()
        if not py.exists():
            raise RuntimeError("语音运行时不存在，请重新安装")

        with self._proc_lock:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self._log_handle = SERVER_LOG_PATH.open("ab")
            env = self._env()
            try:
                self._process = subprocess.Popen(
                    [str(py), "-m", "speech_service"],
                    cwd=str(SOURCE_ROOT),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=self._log_handle,
                    stderr=subprocess.STDOUT,
                    **popen_group_options(),
                )
            except Exception as exc:
                self._log_handle.close()
                self._log_handle = None
                raise RuntimeError(f"启动语音服务失败：{exc}") from exc
            pid = self._process.pid

        # 等健康检查通过（模型懒加载在后台，health 很快即可响应）
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self._process is not None and self._process.poll() is not None:
                raise RuntimeError(f"语音服务启动后立即退出，请查看日志 {SERVER_LOG_PATH}")
            if self._reachable():
                return {"ok": True, "started": True, "message": "语音服务已启动", **self.process_status()}
            time.sleep(0.3)
        raise RuntimeError(f"语音服务 20 秒内未就绪，请查看日志 {SERVER_LOG_PATH} (pid={pid})")

    def stop(self) -> dict[str, Any]:
        """优雅停止：POST shutdown；失败则结束进程树。"""
        # 先请求优雅退出
        try:
            req = urllib.request.Request(
                f"{SPEECH_BASE_URL}/v1/audio/shutdown", data=b"", method="POST"
            )
            with urllib.request.urlopen(req, timeout=2):
                pass
        except Exception:
            pass

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self._reachable(timeout=0.3):
            time.sleep(0.2)

        with self._proc_lock:
            process = self._process
            if process and process.poll() is None:
                terminate_process_tree(process)
            self._process = None
            handle, self._log_handle = self._log_handle, None
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass
        return {"ok": True, "stopped": True, "message": "语音服务已停止", **self.process_status()}

    def shutdown(self) -> None:
        """应用退出时调用。"""
        try:
            self.stop()
        except Exception:
            logger.exception("退出时停止语音服务失败")


speech_manager = SpeechManager()
