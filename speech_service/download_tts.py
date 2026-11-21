"""下载中文 TTS 模型（Matcha baker）与 vocoder。

复用 download.py 的选源（国内镜像优先）、.part 续传、限速换源逻辑。
模型文件走 Hugging Face（hf-mirror.com / huggingface.co），vocoder 走 GitHub release。
TTS 模型下载失败不应阻塞 ASR 服务启动，所以 bootstrap 里是 best-effort 调用。

这里故意用纯中文模型：中英双语模型（VITS melo 等）在 CPU 上 RTF 高、
播报延迟大；纯中文 Matcha 快一个数量级，英文在前端播报前过滤掉。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .download import SOURCE_HF, SOURCE_MIRROR, _download_from, ordered_bases
from .paths import tts_model_dir, tts_vocoder_path

TTS_REPO = "csukuangfj/matcha-icefall-zh-baker"

# 必需文件（相对模型目录）。前三个是合成必需，后三个是数字/日期读法优化。
MODEL_FILES = (
    "model-steps-3.onnx",
    "tokens.txt",
    "lexicon.txt",
    "phone.fst",
    "date.fst",
    "number.fst",
)
# vocoder：GitHub release 主源，HF 镜像备选。
VOCODER_URLS = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/vocoder-models/vocos-22khz-univ.onnx",
    f"{SOURCE_MIRROR}/csukuangfj/sherpa-onnx-vocos-22khz-univ-onnx/resolve/main/vocos-22khz-univ.onnx",
    f"{SOURCE_HF}/csukuangfj/sherpa-onnx-vocos-22khz-univ-onnx/resolve/main/vocos-22khz-univ.onnx",
)


def check_tts(model_dir: Path | None = None, vocoder: Path | None = None) -> list[str]:
    """返回缺失/空文件列表；空列表表示 TTS 模型完整。"""
    model_dir = model_dir or tts_model_dir()
    vocoder = vocoder or tts_vocoder_path()
    missing: list[str] = []
    for name in MODEL_FILES:
        f = model_dir / name
        if not f.exists() or f.stat().st_size == 0:
            missing.append(str(f))
    if not vocoder.exists() or vocoder.stat().st_size == 0:
        missing.append(str(vocoder))
    return missing


def _fetch(urls: list[str], dest: Path, label: str) -> bool:
    """按 URL 顺序下载到 dest（支持 .part 续传），成功返回 True。"""
    if dest.exists() and dest.stat().st_size > 0:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    for idx, url in enumerate(urls, 1):
        print(f"    {label}  源 {idx}/{len(urls)}：{url.split('/')[2]}")
        try:
            _download_from(url, dest, None)
            return True
        except Exception as exc:
            print(f"      失败：{exc}")
    return False


def ensure_tts(model_dir: Path | None = None, vocoder: Path | None = None, quiet: bool = False) -> bool:
    """确保 TTS 模型完整，缺什么下什么。返回是否成功。"""
    model_dir = model_dir or tts_model_dir()
    vocoder = vocoder or tts_vocoder_path()
    if not check_tts(model_dir, vocoder):
        if not quiet:
            print(f"  TTS 模型已就绪：{model_dir}")
        return True

    print("  需要下载中文 TTS 模型（约 125 MB，一次性）…")
    bases = ordered_bases()
    print()
    ok = True
    for index, name in enumerate(MODEL_FILES, 1):
        target = model_dir / name
        if target.exists() and target.stat().st_size > 0:
            continue
        sys.stdout.write(f"  [{index}/{len(MODEL_FILES)}] {name}\n")
        sys.stdout.flush()
        urls = [f"{base}/{TTS_REPO}/resolve/main/{name}" for base in bases]
        if not _fetch(urls, target, name):
            ok = False

    if not vocoder.exists() or vocoder.stat().st_size == 0:
        if not _fetch(list(VOCODER_URLS), vocoder, "vocos-22khz-univ.onnx"):
            ok = False

    if not ok:
        print("  TTS 模型下载不完整，语音播报暂不可用（不影响语音输入）。")
        print(f"  模型目录：{model_dir}")
        return False

    (model_dir / ".manifest.json").write_text(
        json.dumps({"repo": TTS_REPO, "files": list(MODEL_FILES)}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="下载 selp 中文 TTS 模型（Matcha baker）")
    parser.add_argument("--check", action="store_true", help="只检查完整性")
    parser.add_argument("--dir", default="", help="TTS 模型目录")
    args = parser.parse_args()

    target = Path(args.dir) if args.dir else tts_model_dir()
    if args.check:
        missing = check_tts(target)
        if missing:
            print("TTS 模型不完整：")
            for item in missing:
                print("  -", item)
            return 1
        print(f"TTS 模型完整：{target}")
        return 0
    return 0 if ensure_tts(target) else 1


if __name__ == "__main__":
    raise SystemExit(main())
