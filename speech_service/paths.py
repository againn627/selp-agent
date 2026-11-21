"""语音服务资源定位：配置、模型、运行时都放在 selp 的数据目录下。

新架构里，语音服务是被 selp 后端 spawn 的独立进程，所有可写路径都由后端
通过环境变量注入（SELP_SPEECH_DATA_DIR），不再自己猜程序目录/LOCALAPPDATA。
这样数据和 selp 主程序在一起，卸载/备份/清数据都只有一处。

保留同名环境变量覆盖，方便单独调试这个服务。
"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "speech"

# 模型目录的相对位置（相对数据根）
MODEL_SUBDIR = "models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25"
VAD_SUBDIR = "models/silero_vad.onnx"
TTS_MODEL_SUBDIR = "models/matcha-icefall-zh-baker"
# Matcha 模型需要独立 vocoder（vocos-22khz-univ）。
TTS_VOCODER_SUBDIR = "models/vocos-22khz-univ.onnx"


def data_root() -> Path:
    """数据根目录：运行时、模型、配置的落脚点。

    优先顺序：
    1. SELP_SPEECH_DATA_DIR —— selp 后端注入（安装版/开发版的 USER_DATA_DIR/speech）
    2. ASR_DATA_DIR —— 单独调试时的旧变量兜底
    3. %LOCALAPPDATA%/selp/speech —— 都没给时的最后兜底
    """
    for name in ("SELP_SPEECH_DATA_DIR", "ASR_DATA_DIR"):
        env = os.environ.get(name)
        if env:
            return Path(env).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "selp" / APP_NAME


def config_path() -> Path:
    """配置文件路径：数据目录下的 config.toml（允许不存在，用默认值）。"""
    env = os.environ.get("ASR_CONFIG")
    if env:
        return Path(env).expanduser().resolve()
    return data_root() / "config.toml"


def runtime_dir() -> Path:
    """自带 Python 运行时的安装目录。"""
    env = os.environ.get("SELP_SPEECH_RUNTIME_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return data_root() / "runtime" / "python"


def program_root() -> Path:
    """服务源码所在目录（runtime.lock.json / requirements.txt 在这里）。"""
    return Path(__file__).resolve().parent


def model_dir() -> Path:
    """ASR 模型目录。"""
    env = os.environ.get("ASR_MODEL_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return data_root() / MODEL_SUBDIR


def vad_model_path() -> Path:
    """VAD 模型文件路径（长音频分段用，缺失不影响短句）。"""
    env = os.environ.get("ASR_VAD_MODEL")
    if env:
        return Path(env).expanduser().resolve()
    return data_root() / VAD_SUBDIR


def tts_model_dir() -> Path:
    """TTS 纯中文模型目录（matcha-icefall-zh-baker）。"""
    env = os.environ.get("SELP_TTS_MODEL_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return data_root() / TTS_MODEL_SUBDIR


def tts_vocoder_path() -> Path:
    """TTS vocoder 模型文件（vocos-22khz-univ），Matcha 合成必需。"""
    env = os.environ.get("SELP_TTS_VOCODER")
    if env:
        return Path(env).expanduser().resolve()
    return data_root() / TTS_VOCODER_SUBDIR
