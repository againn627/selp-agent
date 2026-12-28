# PyInstaller onedir build for the local FastAPI backend.
#
# Prefer DLLs from the selected interpreter, even when built without conda activate.
import os
import sys
from pathlib import Path

python_roots = list(dict.fromkeys([Path(sys.prefix), Path(sys.base_prefix)]))
dll_dirs = [directory for root in python_roots
            for directory in (root / "Library" / "bin", root / "DLLs", root)
            if directory.is_dir()]
os.environ["PATH"] = os.pathsep.join([*(str(directory) for directory in dll_dirs), os.environ.get("PATH", "")])

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


hiddenimports = collect_submodules("uvicorn") + collect_submodules("tiktoken_ext") + collect_submodules("PIL")
datas = collect_data_files("tiktoken") + collect_data_files("jsonschema_specifications")
datas.append(("selp_agent/agent/prompts/compaction.md", "selp_agent/agent/prompts"))
datas.append(("selp_agent/resources/docs/*.md", "selp_agent/resources/docs"))
# 手机端 PWA 构建产物：由后端同源托管，避免 CORS。
# 未构建时跳过，后端会优雅降级（见 selp_agent/remote/pwa.py）。
_pwa_dist = Path("selp-app/dist").resolve()
if (_pwa_dist / "index.html").is_file():
    datas.append((str(_pwa_dist), "pwa"))
# 语音服务源码：随包分发，由独立 Python 运行时执行，不 import 进后端。
# 运行时/模型首次安装时下载到用户数据目录，不进安装包。
_speech_src = Path("speech_service").resolve()
if (_speech_src / "__main__.py").is_file():
    datas.append((str(_speech_src), "speech_service"))
binaries = [("selp_agent/vendor/rg.exe", "selp_agent/vendor")]
pinned_openssl = {}
if sys.platform == "win32":
    sys.path.insert(0, SPECPATH)
    from selp_agent.runtime_assets import prepare_windows_bundle

    # 只收集清单中校验通过的文件，不复制整个缓存目录。
    datas.extend((str(asset), "runtimes") for asset in prepare_windows_bundle())

    # Pin the exact OpenSSL filenames imported by this Python's _ssl extension.
    # Otherwise bindepend can pick a same-named but incompatible base-env DLL.
    import importlib.util
    import pefile

    ssl_extension = importlib.util.find_spec("_ssl")
    if ssl_extension is None or not ssl_extension.origin:
        raise RuntimeError("构建 Python 缺少 _ssl 扩展，无法打包 HTTPS 支持")
    with pefile.PE(ssl_extension.origin) as ssl_pe:
        dependencies = [entry.dll.decode("ascii") for entry in ssl_pe.DIRECTORY_ENTRY_IMPORT
                        if entry.dll.lower().startswith((b"libssl", b"libcrypto"))]
    for name in dependencies:
        source = next((directory / name for directory in dll_dirs if (directory / name).is_file()), None)
        if source is None:
            raise RuntimeError(f"构建 Python 所属环境缺少 {name}，拒绝从其它环境混入 DLL")
        pinned_openssl[name.lower()] = source.resolve()
        binaries.append((str(source), "."))

# 后端本身不依赖科学计算/机器学习栈。这些包会被打包环境里的其它项目带上，
# 再经 openai 的可选依赖代理（_extras/pandas_proxy、numpy_proxy）以及
# pandas/scipy 的可选导入被 PyInstaller 收进来，单个 torch 就占 360MB。
# 显式排除，避免打包环境里存在什么就打包什么。
unused_packages = [
    # 机器学习 / 科学计算
    "torch", "torchvision", "functorch", "safetensors", "sympy", "mpmath",
    "networkx", "opt_einsum", "pandas", "scipy", "numpy",
    # OCR / 图像识别
    "easyocr", "paddle", "paddleocr", "paddlex", "cv2", "sklearn",
    # 其它开发环境里存在、后端运行时不使用的库
    "PySide6", "shiboken6", "modelscope", "huggingface_hub", "fsspec",
    "matplotlib", "pymupdf", "fitz", "openpyxl", "pypdfium2",
    "pdf2image", "psycopg", "psycopg2", "pymongo", "playwright", "weasyprint",
]


a = Analysis(
    ["scripts/backend_entry.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "tests", "tkinter", *unused_packages],
    noarchive=False,
)
# Fail the build rather than shipping mismatched OpenSSL DLLs again.
for destination, source, _kind in a.binaries:
    expected = pinned_openssl.get(Path(destination).name.lower())
    if expected is not None and Path(source).resolve() != expected:
        raise RuntimeError(f"OpenSSL 来源不匹配：{source}，应为 {expected}")

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="selp-agent-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="selp-agent-backend",
)
