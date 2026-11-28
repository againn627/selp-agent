param(
    [Parameter(Mandatory = $true)] [string] $InstallDir,
    [Parameter(Mandatory = $true)] [string] $AppExecutable
)

$ErrorActionPreference = 'Stop'

function Test-InstalledAppProcess {
    param($Candidate, [string] $Root, [string] $Executable)
    if (-not $Candidate.ExecutablePath) { return $false }
    $candidatePath = [System.IO.Path]::GetFullPath($Candidate.ExecutablePath)
    $appPath = Join-Path $Root $Executable
    $backendPath = Join-Path $Root 'resources\backend\selp-agent-backend.exe'
    return $candidatePath.Equals($appPath, [StringComparison]::OrdinalIgnoreCase) -or
        $candidatePath.Equals($backendPath, [StringComparison]::OrdinalIgnoreCase)
}

function Get-InstalledAppProcesses {
    param([string] $Root, [string] $Executable)
    # Explicit executable paths avoid stopping another install, the development
    # instance, an installer saved here, or unrelated Python/Electron programs.
    $snapshot = @(Get-CimInstance -ClassName Win32_Process -Property ProcessId, ExecutablePath, Name)
    foreach ($candidate in $snapshot) {
        if (-not $candidate.ExecutablePath -and ($candidate.Name -eq $Executable -or $candidate.Name -eq 'selp-agent-backend.exe')) {
            throw 'Cannot inspect a running Selp Agent process. Run the installer with the same privileges as the application.'
        }
        if (Test-InstalledAppProcess $candidate $Root $Executable) { $candidate }
    }
}

function Stop-InstalledAppProcessTree {
    param([int] $ProcessId)
    try {
        & "$env:SystemRoot\System32\taskkill.exe" /PID $ProcessId /T /F 2>&1 | Out-Null
    } catch {
        # A process may exit between inspection and taskkill. The caller checks
        # the remaining paths afterward and reports real permission failures.
        Write-Verbose "Process-tree termination returned: $_"
    }
}

function Invoke-InstalledAppShutdown {
    param([string] $Root, [string] $Executable, [double] $GraceSeconds = 8, [double] $ForceSeconds = 5)
    if (-not [System.IO.Path]::IsPathRooted($Root) -or [System.IO.Path]::GetFileName($Executable) -ne $Executable) {
        throw 'Invalid installation directory or executable name.'
    }
    $Root = [System.IO.Path]::GetFullPath($Root)
    if ($Root.Length -gt [System.IO.Path]::GetPathRoot($Root).Length) {
        $Root = $Root.TrimEnd([char[]]'\/')
    }
    $targets = @(Get-InstalledAppProcesses $Root $Executable)
    if (-not $targets.Count) { return }

    $appPath = Join-Path $Root $Executable
    $hasMain = @($targets | Where-Object { $_.ExecutablePath.Equals($appPath, [StringComparison]::OrdinalIgnoreCase) }).Count -gt 0
    if ($hasMain -and (Test-Path -LiteralPath $appPath -PathType Leaf)) {
        try {
            # Single-instance delivery bypasses the normal close-to-tray choice.
            $request = Start-Process -FilePath $appPath -ArgumentList '--quit-for-install' -WindowStyle Hidden -PassThru
            [void]$request.WaitForExit(3000)
        } catch {
            Write-Verbose "Graceful exit request failed: $_"
        }
        $grace = [Diagnostics.Stopwatch]::StartNew()
        while ($grace.Elapsed.TotalSeconds -lt $GraceSeconds) {
            if (-not @(Get-InstalledAppProcesses $Root $Executable).Count) { return }
            Start-Sleep -Milliseconds 100
        }
    }

    # Older releases do not understand the exit request. Clear only validated
    # app/backend PIDs and their children, then verify that their images exited.
    $force = [Diagnostics.Stopwatch]::StartNew()
    while ($force.Elapsed.TotalSeconds -lt $ForceSeconds) {
        $targets = @(Get-InstalledAppProcesses $Root $Executable)
        if (-not $targets.Count) { return }
        foreach ($candidate in $targets) {
            $current = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($candidate.ProcessId)" -ErrorAction SilentlyContinue
            if ($current -and (Test-InstalledAppProcess $current $Root $Executable)) {
                # Keep this in PowerShell end-to-end; never kill by image name.
                Stop-InstalledAppProcessTree -ProcessId $current.ProcessId
            }
        }
        Start-Sleep -Milliseconds 100
    }
    if (@(Get-InstalledAppProcesses $Root $Executable).Count) {
        throw 'The previous installation still has running processes; no files have been replaced.'
    }
}

# Dot-sourcing exposes the functions to isolated tests without touching processes.
if ($MyInvocation.InvocationName -ne '.') {
    try {
        Invoke-InstalledAppShutdown -Root $InstallDir -Executable $AppExecutable
        exit 0
    } catch {
        Write-Output $_.Exception.Message
        exit 1
    }
}
