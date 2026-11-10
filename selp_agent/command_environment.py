"""Platform shell selection and invocation, shared by runtime and tools."""

from __future__ import annotations

import base64
import platform
from dataclasses import dataclass
from pathlib import Path


POWERSHELL_SYNTAX = """\
使用 PowerShell 7 语法；命令用分号或 && 连接，路径使用引号，调用带引号的程序路径用 & '路径'。
不要使用 CMD 的 cd /d、set VAR=value 或 Bash 的 export；环境变量使用 $env:NAME。
搜索文件内容优先使用 grep_files；Select-String 没有 -Recurse 参数，递归时先用 Get-ChildItem -Recurse -File 再通过管道传给 Select-String。
PowerShell 语法错误会中止脚本；原生命令非零退出不会中止脚本，命令结束后的退出码即工具返回的 exit_code。
"""

POSIX_SYNTAX = "使用 {name} 语法；管道会保留前序命令的失败退出码。"

SHELL_DESCRIPTION_TEMPLATE = """\
实际解释器：{executable}（{name}）。
{syntax}
工作目录是当前项目主目录，无项目时为用户目录；输出使用 UTF-8。
"""


@dataclass(frozen=True)
class ShellSpec:
    name: str
    executable: Path
    managed: bool

    def environment(self, work_dir: str | Path) -> dict[str, str]:
        return {
            "shell": self.name,
            "shell_path": str(self.executable),
            "cwd": str(Path(work_dir).resolve()),
            "output_encoding": "utf-8",
        }

    def describe(self) -> str:
        """模型看到的解释器说明；与 argv 使用同一个 ShellSpec。"""
        syntax = POWERSHELL_SYNTAX if self.name == "pwsh" else POSIX_SYNTAX.format(name=self.name)
        return SHELL_DESCRIPTION_TEMPLATE.format(
            executable=self.executable, name=self.name, syntax=syntax.strip(),
        ).strip()

    def argv(self, command: str) -> list[str]:
        if self.name == "pwsh":
            # EncodedCommand avoids Windows command-line quoting and Unicode loss.
            # 不开启 $PSNativeCommandUseErrorActionPreference：否则原生命令非零退出会抛
            # NativeCommandExitException，真实 stderr 被异常信息抢走；改为执行后按
            # $LASTEXITCODE 决定退出码，stderr 由原生命令直通。
            # 对象的默认表格格式化会延迟输出，必须在检查退出码前完成 Out-Default。
            # 纯 PowerShell 命令的 $LASTEXITCODE 可能为 $null，不能把它当作非零退出。
            script = (
                "[Console]::InputEncoding = [Console]::OutputEncoding = "
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
                "$ErrorActionPreference = 'Stop'\n"
                "$native = 0\n"
                "$ok = $true\n"
                "try {\n& {\n" + command + "\n} | Out-Default\n"
                "$ok = $?\n$native = $LASTEXITCODE\n"
                "} catch {\n[Console]::Error.WriteLine($_.ToString())\n"
                "if ($_.InvocationInfo.PositionMessage) { [Console]::Error.WriteLine($_.InvocationInfo.PositionMessage.Trim()) }\n"
                "exit 1\n}\n"
                "if ($null -ne $native -and $native -ne 0) { exit $native }\n"
                "if (-not $ok) { exit 1 }\n"
            )
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            return [str(self.executable), "-NoLogo", "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass", "-OutputFormat", "Text", "-EncodedCommand", encoded]
        return [str(self.executable), "-o", "pipefail", "-c", command]


def select_shell(runtime_root: Path) -> ShellSpec:
    """按后端宿主系统选择 Shell，不读取模型输出或当前终端的 Shell。

    Windows 使用应用管理的 PowerShell 7；macOS/Linux 使用系统 Shell。
    此处只确定路径，是否可用由 SharedRuntimeManager 在执行前检查。
    """
    system = platform.system()
    if system == "Windows":
        return ShellSpec("pwsh", runtime_root / "powershell" / "pwsh.exe", True)
    if system == "Darwin":
        return ShellSpec("zsh", Path("/bin/zsh"), False)
    if system == "Linux":
        return ShellSpec("bash", Path("/bin/bash"), False)
    raise RuntimeError(f"暂不支持的命令运行系统: {system}")
