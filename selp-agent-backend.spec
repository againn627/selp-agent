# PyInstaller onedir build for the local FastAPI backend.
#
# 构建时请使用后端开发环境自己的解释器（SELPA_PYTHON_PATH），并让该环境的
# Library\bin 排在 PATH 前面（激活 conda 环境后构建即可）。否则 PyInstaller
# 会把 base 环境的 libssl/libcrypto 收进包，_ssl 因版本不匹配无法加载。
from PyInstaller.utils.hooks import collect_data_files, collect_submodules


hiddenimports = collect_submodules("uvicorn") + collect_submodules("tiktoken_ext")
datas = collect_data_files("tiktoken") + collect_data_files("jsonschema_specifications")
binaries = [("selp_agent/vendor/rg.exe", "selp_agent/vendor")]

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
    "matplotlib", "PIL", "pymupdf", "fitz", "openpyxl", "pypdfium2",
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
