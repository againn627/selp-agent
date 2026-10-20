# PyInstaller onedir build for the local FastAPI backend.
from PyInstaller.utils.hooks import collect_data_files, collect_submodules


hiddenimports = collect_submodules("uvicorn") + collect_submodules("tiktoken_ext")
datas = collect_data_files("tiktoken") + collect_data_files("jsonschema_specifications")
binaries = [("selp_agent/vendor/rg.exe", "selp_agent/vendor")]


a = Analysis(
    ["scripts/backend_entry.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "tests", "tkinter"],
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
