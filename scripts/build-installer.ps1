$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

function Invoke-BuildStep {
    param(
        [Parameter(Mandatory = $true)] [string] $File,
        [Parameter(Mandatory = $true)] [string[]] $Arguments,
        [Parameter(Mandatory = $true)] [string] $Name
    )

    Write-Host "[$Name]"
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
}

function Stop-ProjectElectron {
    $expectedPath = [System.IO.Path]::GetFullPath(
        (Join-Path $repoRoot "node_modules\electron\dist\electron.exe")
    )
    $stopped = 0
    Get-Process electron -ErrorAction SilentlyContinue | ForEach-Object {
        try {
            $processPath = [System.IO.Path]::GetFullPath($_.Path)
            if ($processPath.Equals($expectedPath, [System.StringComparison]::OrdinalIgnoreCase)) {
                Stop-Process -Id $_.Id -Force
                $stopped++
            }
        } catch {
            # Ignore processes that exit or become inaccessible during inspection.
        }
    }
    if ($stopped -gt 0) {
        Write-Host "Stopped $stopped project Electron process(es)."
        Start-Sleep -Milliseconds 800
    }
}

function Get-UsablePython {
    # 查找可用的 Python 3.11+，返回 @{ Cmd; Args; Version }；找不到返回 $null。
    # 说明：Windows 的 Microsoft Store "应用执行别名" 会在 WindowsApps 目录生成
    # 0 字节的 python.exe 占位文件，导致 PATH 中的 python 命令实际不可用（退出码 9009）。
    # 这里会跳过 0 字节占位文件，并依次尝试：PATH 中的真实 python -> 常见安装位置 -> py 启动器。
    # 另外会排除 SelpAgent 共享运行时（~\.selp-agent\runtime）下的解释器，避免污染共享环境。
    $sharedRuntime = Join-Path $env:USERPROFILE '.selp-agent\runtime'
    $candidates = New-Object System.Collections.ArrayList

    # 1) PATH 中的 python / python3（跳过 0 字节的 Store 占位文件与共享运行时）
    foreach ($name in @('python', 'python3')) {
        $cmdInfo = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmdInfo) { continue }
        try {
            if ((Get-Item -LiteralPath $cmdInfo.Source -ErrorAction Stop).Length -eq 0) { continue }
        } catch {
            continue
        }
        if ($sharedRuntime -and $cmdInfo.Source.StartsWith($sharedRuntime, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
        [void]$candidates.Add(@{ Label = $name; Cmd = $cmdInfo.Source; Args = @() })
    }

    # 2) 常见安装位置兜底
    $searchRoots = New-Object System.Collections.ArrayList
    $localPython = Join-Path $env:LOCALAPPDATA 'Programs\Python'
    if (Test-Path -LiteralPath $localPython) { [void]$searchRoots.Add($localPython) }
    foreach ($p in @('C:\Python311', 'C:\Python312', 'C:\Python313',
                     'D:\miniconda', 'D:\Anaconda3',
                     'C:\ProgramData\miniconda3', 'C:\ProgramData\Anaconda3')) {
        if (Test-Path -LiteralPath $p) { [void]$searchRoots.Add($p) }
    }
    foreach ($root in $searchRoots) {
        $exe = Join-Path $root 'python.exe'
        if (Test-Path -LiteralPath $exe) {
            [void]$candidates.Add(@{ Label = $exe; Cmd = $exe; Args = @() })
        }
    }

    # 3) Python Launcher（py -3）兜底
    $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        [void]$candidates.Add(@{ Label = 'py -3'; Cmd = $pyLauncher.Source; Args = @('-3') })
    }

    foreach ($cand in $candidates) {
        $probe = & $cand.Cmd $cand.Args -c "import sys; print('.'.join(map(str, sys.version_info[:3]))); print(sys.executable)" 2>&1
        if ($LASTEXITCODE -ne 0) { continue }
        $lines = @($probe | Out-String) -split "`r?`n" | Where-Object { $_ -ne '' }
        if ($lines.Count -lt 2) { continue }
        $versionText = $lines[0].Trim()
        $realExe = $lines[1].Trim()
        try {
            $v = [version]$versionText
        } catch {
            continue
        }
        if ($v -ge [version]"3.11" -and (Test-Path -LiteralPath $realExe)) {
            return @{ Label = $cand.Label; Cmd = $realExe; Args = @(); Version = $versionText }
        }
    }
    return $null
}

function Clear-PackagingStaging {
    $releaseRoot = [System.IO.Path]::GetFullPath((Join-Path $repoRoot "release"))
    foreach ($name in @("win-unpacked", "win-unpacked.tmp")) {
        $target = [System.IO.Path]::GetFullPath((Join-Path $releaseRoot $name))
        if (-not $target.StartsWith(
            $releaseRoot + [System.IO.Path]::DirectorySeparatorChar,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "Refusing to clean an unexpected path: $target"
        }
        if (Test-Path -LiteralPath $target) {
            Remove-Item -LiteralPath $target -Recurse -Force
        }
    }
}

function Invoke-PackagingWithRetry {
    $attempts = 3
    for ($attempt = 1; $attempt -le $attempts; $attempt++) {
        Clear-PackagingStaging
        Write-Host "[4/4 Packaging Windows installer - attempt $attempt/$attempts]"
        & npm.cmd run pack:win
        if ($LASTEXITCODE -eq 0) {
            return
        }
        if ($attempt -lt $attempts) {
            Write-Host "Packaging was interrupted by a file lock. Retrying..." -ForegroundColor Yellow
            Start-Sleep -Seconds 3
        }
    }
    throw "Windows installer packaging failed after $attempts attempts"
}

$exitCode = 0
try {
    Get-Command node -ErrorAction Stop | Out-Null
    Get-Command npm.cmd -ErrorAction Stop | Out-Null

    $pythonInfo = Get-UsablePython
    if (-not $pythonInfo) {
        throw "未找到可用的 Python 3.11+。请先安装 Python 3.11 或更高版本，并确保能通过 python 或 py 命令调用。"
    }
    $pythonVersion = [version]$pythonInfo.Version
    # 将 Python 所在目录加入 PATH，确保 npm 脚本内部调用的 "python" 也命中同一解释器
    $pythonDir = Split-Path -Parent $pythonInfo.Cmd
    if ($pythonDir -and ($env:PATH -notlike "*$pythonDir*")) {
        $env:PATH = "$pythonDir;$env:PATH"
    }

    Write-Host "Selp Agent Windows installer build"
    Write-Host "Repository: $repoRoot"
    Write-Host "Python: $($pythonInfo.Label) ($($pythonInfo.Version))"
    Write-Host ""

    Stop-ProjectElectron
    Invoke-BuildStep $pythonInfo.Cmd @($pythonInfo.Args + @("-m", "pip", "install", "-e", ".", "pyinstaller")) "1/4 Installing Python dependencies"
    Invoke-BuildStep "npm.cmd" @("install") "2/4 Installing Node dependencies"
    # 分开构建前端和后端。后端直接使用已探测到的 Python 绝对路径，
    # 避免 npm.cmd 内部由 cmd.exe 再解析裸 "python" 时因双击启动环境不同而返回 9009。
    Invoke-BuildStep "npm.cmd" @("run", "build") "3/4 Building frontend"
    Invoke-BuildStep $pythonInfo.Cmd @($pythonInfo.Args + @(
        "-m", "PyInstaller", "--noconfirm", "--clean",
        "--distpath", "dist-backend", "--workpath", "build/backend",
        "selp-agent-backend.spec"
    )) "3/4 Building backend"
    Invoke-PackagingWithRetry

    $appVersionOutput = & node -p "require('./package.json').version" 2>&1
    $nodeExitCode = $LASTEXITCODE
    $appVersion = if ($null -eq $appVersionOutput) {
        ""
    } else {
        ($appVersionOutput | Out-String).Trim()
    }
    if ($nodeExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($appVersion)) {
        $detail = if ([string]::IsNullOrWhiteSpace($appVersion)) { "无输出" } else { $appVersion }
        throw "无法读取 package.json 版本（退出码: $nodeExitCode）：$detail"
    }
    $installer = Join-Path $repoRoot "release\Selp Agent-Setup-$appVersion-x64.exe"
    Write-Host ""
    Write-Host "Build completed."
    if (Test-Path -LiteralPath $installer) {
        Write-Host "Installer: $installer"
        Start-Process explorer.exe -ArgumentList @("/select,`"$installer`"")
    } else {
        $releaseDir = Join-Path $repoRoot "release"
        Write-Host "Release directory: $releaseDir"
        Start-Process explorer.exe -ArgumentList @("`"$releaseDir`"")
    }
} catch {
    $exitCode = 1
    Write-Host ""
    Write-Host "Build failed: $($_.Exception.Message)" -ForegroundColor Red
}

Read-Host "Press Enter to close"
exit $exitCode
