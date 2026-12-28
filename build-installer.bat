@echo off
setlocal
cd /d "%~dp0"
set "SELPA_BUILD_FILE=%~f0"
set "SELPA_BUILD_ARGUMENT=%~1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$text = Get-Content -LiteralPath $env:SELPA_BUILD_FILE -Raw -Encoding UTF8; if ($text -match '(?ms)^# POWERSHELL\r?\n(.*)$') { & ([scriptblock]::Create($Matches[1])) } else { exit 1 }"
exit /b %ERRORLEVEL%
# POWERSHELL
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $env:SELPA_BUILD_FILE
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

function Get-UsablePython {
    # 查找可用的 Python 3.11+，返回 @{ Cmd; Version }；找不到返回 $null。
    # 说明：Windows 的 Microsoft Store "应用执行别名" 会在 WindowsApps 目录生成
    # 0 字节的 python.exe 占位文件，导致 PATH 中的 python 命令实际不可用（退出码 9009）。
    # 这里会跳过 0 字节占位文件，并依次尝试：PATH 中的真实 python -> py 启动器。
    # 另外会排除 SelpAgent 共享运行时（~\.selp-agent\runtime）下的解释器，避免污染共享环境。
    $sharedRuntime = Join-Path $env:USERPROFILE '.selp-agent\runtime'
    $devRuntime = Join-Path $repoRoot '.selp-agent-data\runtime'
    $candidates = New-Object System.Collections.ArrayList

    foreach ($exe in @($env:SELPA_PYTHON_PATH, (Join-Path $repoRoot '.venv\Scripts\python.exe'))) {
        if ($exe -and (Test-Path -LiteralPath $exe -PathType Leaf)) {
            [void]$candidates.Add(@{ Label = $exe; Cmd = $exe; Args = @() })
        }
    }
    $devEnv = Join-Path $repoRoot '.env'
    if (Test-Path -LiteralPath $devEnv) {
        foreach ($line in Get-Content -LiteralPath $devEnv -Encoding UTF8) {
            if ($line -match '^\s*SELPA_PYTHON_PATH\s*=\s*(.*?)\s*$') {
                $configured = $Matches[1].Trim().Trim('"').Trim("'")
                if (Test-Path -LiteralPath $configured -PathType Leaf) {
                    [void]$candidates.Add(@{ Label = 'project .env'; Cmd = $configured; Args = @() })
                }
            }
        }
    }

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

    # 无 PATH 配置时尝试官方启动器。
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
        $inRuntime = $realExe.StartsWith($sharedRuntime + '\', [System.StringComparison]::OrdinalIgnoreCase) -or
            $realExe.StartsWith($devRuntime + '\', [System.StringComparison]::OrdinalIgnoreCase)
        if ($v -ge [version]"3.11" -and -not $inRuntime -and (Test-Path -LiteralPath $realExe)) {
            return @{ Label = $cand.Label; Cmd = $realExe; Version = $versionText }
        }
    }
    return $null
}

# Build settings belong to this invocation; never persist them in Windows.
$env:NODE_ENV = 'production'
$env:VITE_ELECTRON = 'true'
$env:VITE_BACKEND_URL = 'http://127.0.0.1:6790'
foreach ($name in @('SELPA_USER_DATA_DIR', 'SELPA_BACKEND_PORT', 'SELPA_BROWSER_TOKEN', 'SELPA_ELECTRON_PID', 'ELECTRON_RUN_AS_NODE')) {
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
}
Get-ChildItem Env: | Where-Object { $_.Name.StartsWith('_PYI_') } | ForEach-Object {
    Remove-Item -LiteralPath ("Env:" + $_.Name)
}

# 只影响当前构建进程及其子进程。不要导入 Windows 的代理配置。
foreach ($name in @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'PIP_PROXY', 'ELECTRON_GET_USE_PROXY',
                    'npm_config_proxy', 'npm_config_https_proxy', 'npm_config_http_proxy',
                    'GLOBAL_AGENT_HTTP_PROXY', 'GLOBAL_AGENT_HTTPS_PROXY', 'NODE_USE_ENV_PROXY')) {
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
}
$env:NO_PROXY = '*'
$env:npm_config_noproxy = '*'
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
$env:PIP_CONFIG_FILE = 'nul'
$npmInstall = @("install", "--include=dev", "--prefer-offline", "--no-audit", "--no-fund")

$exitCode = 0
try {
    Get-Command node -ErrorAction Stop | Out-Null
    Get-Command npm.cmd -ErrorAction Stop | Out-Null

    $pythonInfo = Get-UsablePython
    if (-not $pythonInfo) {
        throw "未找到可用的 Python 3.11+。请先安装 Python 3.11 或更高版本，并确保能通过 python 或 py 命令调用。"
    }
    $appProject = [System.IO.Path]::GetFullPath((Join-Path $repoRoot "selp-app"))

    Write-Host "Selp Agent Windows installer build"
    Write-Host "Repository: $repoRoot"
    Write-Host "Python: $($pythonInfo.Label) ($($pythonInfo.Version))"
    Write-Host ""

    # PyInstaller 直接读取项目源码，只需补齐依赖，避免每次创建隔离环境、重装本项目。
    $requirements = & $pythonInfo.Cmd -c "import tomllib; print(*tomllib.load(open('pyproject.toml','rb'))['project']['dependencies'], sep=chr(10))"
    if ($LASTEXITCODE -ne 0 -or -not $requirements) { throw "Cannot read pyproject.toml" }
    Invoke-BuildStep $pythonInfo.Cmd (@("-m", "pip", "install", "pyinstaller") + $requirements) "1/5 Installing Python dependencies"
    Invoke-BuildStep "npm.cmd" $npmInstall "2/5 Installing Node dependencies"
    # 分开构建前端和后端。后端直接使用已探测到的 Python 绝对路径，
    # 避免 npm.cmd 内部由 cmd.exe 再解析裸 "python" 时因双击启动环境不同而返回 9009。
    Invoke-BuildStep "npm.cmd" @("run", "build") "3/5 Building desktop frontend"
    # 手机端 PWA：独立项目，先装依赖再构建，产物随后端一起打包。
    if (Test-Path -LiteralPath $appProject) {
        Push-Location $appProject
        try {
            # NODE_ENV=production 会让裸 npm install 修剪 devDependencies（vite-plugin-pwa 等），显式保留。
            Invoke-BuildStep "npm.cmd" $npmInstall "4/5 Installing mobile app dependencies"
            Invoke-BuildStep "npm.cmd" @("run", "build") "4/5 Building mobile PWA"
        } finally {
            Pop-Location
        }
    } else {
        Write-Host "[4/5 Building mobile PWA] skipped: $appProject not found" -ForegroundColor Yellow
    }
    Invoke-BuildStep $pythonInfo.Cmd @(
        "-m", "PyInstaller", "--noconfirm",
        "--distpath", "dist-backend", "--workpath", "build/backend",
        "selp-agent-backend.spec"
    ) "5/5 Building backend"
    Invoke-BuildStep "npm.cmd" @("run", "pack:win") "Packaging Windows installer"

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
    if (-not (Test-Path -LiteralPath $installer) -or (Get-Item -LiteralPath $installer).Length -eq 0) {
        throw "Installer was not produced: $installer"
    }
    Write-Host "Installer: $installer"
} catch {
    $exitCode = 1
    Write-Host ""
    Write-Host "Build failed: $($_.Exception.Message)" -ForegroundColor Red
}

if ($env:SELPA_BUILD_ARGUMENT -ne '--non-interactive') { [void](Read-Host "Press Enter to close") }
exit $exitCode
