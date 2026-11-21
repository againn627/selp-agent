"""中文语音播报（TTS）引擎封装：懒加载 + 空闲卸载 + 独立生命周期。

和 AsrEngine 完全同构：进程常驻、模型按需加载、闲置自动卸载、可手动预热/卸载。
ASR 与 TTS 各持一个实例，互不干扰——只打字不说话时两个模型都不占内存，
只说话不播报时只加载识别模型。
"""
from __future__ import annotations

import io
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

logger = logging.getLogger("asr.tts")


@dataclass
class SpeakResult:
    wav: bytes
    sample_rate: int
    duration: float
    elapsed: float
    load_elapsed: float


class TtsEngine:
    def __init__(
        self,
        model_dir: Path,
        vocoder: Path | None = None,
        num_threads: int = 2,
        idle_unload_seconds: int = 300,
        enabled: bool = True,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.vocoder = Path(vocoder) if vocoder else None
        self.num_threads = num_threads
        self.idle_unload_seconds = idle_unload_seconds
        self.enabled = enabled

        self._tts = None
        self._lock = threading.Lock()          # 合成串行，避免多线程抢 CPU
        self._state_lock = threading.Lock()    # 保护 _tts 生命周期
        self._loading = False
        self._last_used = 0.0
        self._loaded_at = 0.0
        self._stop = threading.Event()
        self._reaper: threading.Thread | None = None

    # ---------- 模型生命周期 ----------

    def check_model(self) -> list[str]:
        """返回缺失的模型文件；空列表表示可用。

        Matcha baker 是纯中文模型，需模型/音素表/词典，外加独立 vocoder。
        """
        missing: list[str] = []
        for name in ("model-steps-3.onnx", "tokens.txt", "lexicon.txt"):
            if not (self.model_dir / name).exists():
                missing.append(str(self.model_dir / name))
        if not self.vocoder or not self.vocoder.exists():
            missing.append(str(self.vocoder or "(未配置 vocoder)"))
        return missing

    def _build(self):
        import sherpa_onnx

        cfg = sherpa_onnx.OfflineTtsConfig()
        model = cfg.model
        model.num_threads = self.num_threads
        model.provider = "cpu"
        matcha = model.matcha
        matcha.acoustic_model = str(self.model_dir / "model-steps-3.onnx")
        matcha.tokens = str(self.model_dir / "tokens.txt")
        matcha.lexicon = str(self.model_dir / "lexicon.txt")
        matcha.vocoder = str(self.vocoder)
        # rule fsts：数字/日期读法更自然，文件在模型目录里就带上
        fsts = [
            self.model_dir / "phone.fst",
            self.model_dir / "date.fst",
            self.model_dir / "number.fst",
        ]
        fsts = [f for f in fsts if f.exists()]
        if fsts:
            cfg.rule_fsts = ",".join(str(f) for f in fsts)

        tts = sherpa_onnx.OfflineTts(config=cfg)
        if tts.num_speakers == 0:
            raise RuntimeError("TTS 模型没有可用音色")
        return tts

    def _ensure_loaded(self) -> float:
        """确保模型在内存中，返回本次加载耗时（已加载则返回 0）。"""
        with self._state_lock:
            if self._tts is not None:
                return 0.0
            owner = not self._loading
            if owner:
                self._loading = True

        if not owner:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                with self._state_lock:
                    if self._tts is not None:
                        return 0.0
                    if not self._loading:
                        break
                time.sleep(0.05)
            raise RuntimeError("TTS 模型加载未完成")

        try:
            missing = self.check_model()
            if missing:
                raise FileNotFoundError("TTS 模型文件缺失：" + "；".join(missing))
            started = time.perf_counter()
            tts = self._build()
            cost = time.perf_counter() - started
            with self._state_lock:
                self._tts = tts
                self._loaded_at = time.monotonic()
            logger.info("TTS 模型加载完成，耗时 %.2fs", cost)
            return cost
        finally:
            with self._state_lock:
                self._loading = False

    def warmup(self) -> float:
        """加载模型并合成一句极短文本，把首次推理开销前置。"""
        load_cost = self._ensure_loaded()
        if load_cost == 0.0:
            return 0.0
        with self._lock:
            self._tts.generate("你好")
            self._last_used = time.monotonic()
        return load_cost

    def unload(self, reason: str = "manual") -> bool:
        with self._state_lock:
            if self._tts is None:
                return False
            self._tts = None
        logger.info("已卸载 TTS 模型（%s），内存已释放", reason)
        return True

    def _reap_loop(self) -> None:
        interval = max(5, min(60, self.idle_unload_seconds // 4))
        while not self._stop.wait(interval):
            if self.idle_unload_seconds <= 0:
                continue
            with self._state_lock:
                loaded = self._tts is not None
            if not loaded or self._lock.locked():
                continue
            if time.monotonic() - self._last_used >= self.idle_unload_seconds:
                self.unload(f"空闲超过 {self.idle_unload_seconds}s")

    def start_reaper(self) -> None:
        if self.idle_unload_seconds <= 0 or self._reaper is not None:
            return
        self._reaper = threading.Thread(target=self._reap_loop, name="tts-reaper", daemon=True)
        self._reaper.start()

    def stop_reaper(self) -> None:
        self._stop.set()

    # ---------- 合成 ----------

    def speak(self, text: str, sid: int = 0, speed: float = 1.0) -> SpeakResult:
        text = (text or "").strip()
        if not text:
            raise ValueError("播报文本为空")
        if len(text) > 4000:
            raise ValueError("播报文本过长（最多 4000 字）")
        load_cost = self._ensure_loaded()
        started = time.perf_counter()
        with self._lock:
            tts = self._tts
            if tts is None:
                raise RuntimeError("TTS 模型已被卸载，请重试")
            audio = tts.generate(text, sid=sid, speed=speed)
            samples = np.asarray(audio.samples, dtype=np.float32)
            sample_rate = int(audio.sample_rate)
            self._last_used = time.monotonic()
        elapsed = time.perf_counter() - started
        buffer = io.BytesIO()
        sf.write(buffer, samples, sample_rate, format="WAV", subtype="PCM_16")
        duration = samples.shape[0] / sample_rate if sample_rate else 0.0
        return SpeakResult(
            wav=buffer.getvalue(),
            sample_rate=sample_rate,
            duration=duration,
            elapsed=elapsed,
            load_elapsed=load_cost,
        )

    # ---------- 状态 ----------

    def status(self) -> dict:
        with self._state_lock:
            loaded = self._tts is not None
            loaded_at = self._loaded_at
        return {
            "enabled": self.enabled,
            "loaded": loaded,
            "loaded_seconds": round(time.monotonic() - loaded_at, 1) if loaded else None,
            "idle_seconds": round(time.monotonic() - self._last_used, 1) if self._last_used else None,
            "model_dir": str(self.model_dir),
            "num_threads": self.num_threads,
            "idle_unload_seconds": self.idle_unload_seconds,
            "model_ready": not self.check_model(),
        }
