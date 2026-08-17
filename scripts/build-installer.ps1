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
    Get-Command python -ErrorAction Stop | Out-Null

    $pythonVersionText = (& python -c "import sys; print('.'.join(map(str, sys.version_info[:3])))").Trim()
    if ($LASTEXITCODE -ne 0 -or [version]$pythonVersionText -lt [version]"3.11") {
        throw "Python 3.11 or newer is required. Detected: $pythonVersionText"
    }

    Write-Host "Selp Agent Windows installer build"
    Write-Host "Repository: $repoRoot"
    Write-Host "Python: $pythonVersionText"
    Write-Host ""

    Stop-ProjectElectron
    Invoke-BuildStep "python" @("-m", "pip", "install", "-e", ".", "pyinstaller") "1/4 Installing Python dependencies"
    Invoke-BuildStep "npm.cmd" @("install") "2/4 Installing Node dependencies"
    Invoke-BuildStep "npm.cmd" @("run", "build:app") "3/4 Building application"
    Invoke-PackagingWithRetry

    $appVersion = (& node -p "require('./package.json').version").Trim()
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
