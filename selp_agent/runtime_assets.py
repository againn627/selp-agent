"""安装包和开发环境共用的 Windows 运行时清单。"""

import hashlib
import os
import shutil
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

PYTHON_VERSION = "3.12.10"
NODE_VERSION = "22.17.0"
POWERSHELL_VERSION = "7.7.1"


@dataclass(frozen=True)
class Asset:
    name: str
    sha256: str
    urls: tuple[str, ...]

    def valid(self, path: Path) -> bool:
        if not path.is_file():
            return False
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest() == self.sha256

    def prepare(self, cache: Path, local: Path | None = None) -> Path:
        target = cache / self.name
        if self.valid(target):
            return target
        cache.mkdir(parents=True, exist_ok=True)
        # 同一目录内原子替换，下载中断时不会留下看似完整的包。
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        errors = []
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            part = Path(tmp) / self.name
            if local and self.valid(local):
                shutil.copyfile(local, part)
            else:
                for url in self.urls:
                    try:
                        print(f"Downloading {self.name} from {url}", flush=True)
                        with direct.open(url, timeout=45) as response, part.open("wb") as output:
                            shutil.copyfileobj(response, output)
                        if not self.valid(part):
                            raise ValueError("SHA256 校验失败")
                        break
                    except Exception as exc:
                        errors.append(f"{url}: {exc}")
                else:
                    raise RuntimeError(f"请将 {self.name} 放入 {cache} 后重试。{' | '.join(errors)}")
            part.replace(target)
        return target


PIP = Asset(
    "pip-25.0.1-py3-none-any.whl",
    "c46efd13b6aa8279f33f2864459c8ce587ea6a1a59ee20de055868d8f7688f7f",
    ("https://files.pythonhosted.org/packages/c9/bc/b7db44f5f39f9d0494071bddae6880eb645970366d0a200022a1a93d57f5/pip-25.0.1-py3-none-any.whl",),
)
VOCAB = Asset(
    "9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
    "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    ("https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken",),
)


def windows_assets(arch: str) -> dict[str, Asset]:
    if arch not in ("x64", "arm64"):
        raise ValueError(f"不支持的 Windows 架构: {arch}")
    python_arch = "amd64" if arch == "x64" else arch
    python = f"python-{PYTHON_VERSION}-embed-{python_arch}.zip"
    node = f"node-v{NODE_VERSION}-win-{arch}.zip"
    shell = f"PowerShell-{POWERSHELL_VERSION}-win-{arch}.zip"
    release = f"github-release/PowerShell/PowerShell/v{POWERSHELL_VERSION}%20Release%20of%20PowerShell"
    return {
        "shell": Asset(shell, {
            "x64": "8f4c3878c8da9a5a599c23294fd585ab3c4269a4ec140cf18b7904cdca132a48",
            "arm64": "b0717912547d5ec7c1cf02ab61543fe1034ac6d1e91a4bba96d317cab5b9fe42",
        }[arch], (
            f"https://mirror.nju.edu.cn/{release}/{shell}",
            f"https://mirrors.sustech.edu.cn/{release}/{shell}",
            f"https://github.com/PowerShell/PowerShell/releases/download/v{POWERSHELL_VERSION}/{shell}",
        )),
        "python": Asset(python, {
            "x64": "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3",
            "arm64": "3065efc3d382d1cda66757ac71ade11904fa6e350f5a97eb74811acd71ba5532",
        }[arch], (
            f"https://mirrors.aliyun.com/python-release/windows/{python}",
            f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{python}",
        )),
        "node": Asset(node, {
            "x64": "721ab118a3aac8584348b132767eadf51379e0616f0db802cc1e66d7f0d98f85",
            "arm64": "78355dc9ca117bb71d3f081e4b1b281855e2b134f3939bb0ca314f7567b0e621",
        }[arch], (
            f"https://npmmirror.com/mirrors/node/v{NODE_VERSION}/{node}",
            f"https://nodejs.org/dist/v{NODE_VERSION}/{node}",
        )),
        "pip": PIP,
    }


BUILD_CACHE = Path(__file__).resolve().parents[1] / ".packaging" / "runtimes"


def prepare_windows_bundle() -> list[Path]:
    import sysconfig

    tokenizer_cache = (os.getenv("TIKTOKEN_CACHE_DIR") or os.getenv("DATA_GYM_CACHE_DIR")
                       or Path(tempfile.gettempdir()) / "data-gym-cache")
    local = {
        VOCAB: Path(tokenizer_cache) / VOCAB.name,
        PIP: Path(sysconfig.get_path("stdlib")) / "ensurepip" / "_bundled" / PIP.name,
    }
    assets = [*windows_assets("x64").values(), VOCAB]
    with ThreadPoolExecutor(max_workers=len(assets)) as pool:
        return list(pool.map(lambda asset: asset.prepare(BUILD_CACHE, local.get(asset)), assets))
