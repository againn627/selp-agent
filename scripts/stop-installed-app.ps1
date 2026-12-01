param(
    [Parameter(Mandatory = $true)] [string] $InstallDir,
    [Parameter(Mandatory = $true)] [string] $AppExecutable,
    [string] $UninstallerExecutable = '',
    [switch] $CheckFiles,
    [string] $LogPath = (Join-Path $env:TEMP 'Selp-Agent-install.log')
)

$ErrorActionPreference = 'Stop'

function Write-InstallLog {
    param([string] $Message)
    try { Add-Content -LiteralPath $LogPath -Value "$(Get-Date -Format o) $Message" -Encoding UTF8 } catch { }
}

function Get-InstalledFileProblem {
    param([string] $Root, [string] $Uninstaller)
    if (-not ('SelpInstaller.FileAccess' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
namespace SelpInstaller {
    public static class FileAccess {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);
        public static int DeleteAccessError(string path) {
            // Mapped DLLs may allow delete access but reject overwrite access.
            // Request both without actually modifying or deleting the file.
            using (var handle = CreateFile(path, 0x10002, 7, IntPtr.Zero, 3, 0x80, IntPtr.Zero)) {
                return handle.IsInvalid ? Marshal.GetLastWin32Error() : 0;
            }
        }
    }
}
'@
    }
    if (-not (Test-Path -LiteralPath $Root -PathType Container)) { return }
    foreach ($file in Get-ChildItem -LiteralPath $Root -Recurse -File) {
        # An uninstaller can run from its own installation directory. NSIS
        # removes its own image separately; it must not wait on itself here.
        if ($Uninstaller -and $file.FullName -eq (Join-Path $Root $Uninstaller)) { continue }
        $code = [SelpInstaller.FileAccess]::DeleteAccessError($file.FullName)
        if ($code -ne 0 -and $code -ne 2 -and $code -ne 3) {
            return [pscustomobject]@{ Path = $file.FullName; Code = $code }
        }
    }
}

function Wait-InstalledAppFiles {
    param([string] $Root, [string] $Uninstaller, [double] $TimeoutSeconds = 20)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        $problem = Get-InstalledFileProblem $Root $Uninstaller
        if (-not $problem) { return }
        Write-InstallLog "File not ready: $($problem.Path); Win32=$($problem.Code)"
        if ($timer.Elapsed.TotalSeconds -ge $TimeoutSeconds) {
            throw "Cannot replace file: $($problem.Path) (Windows error $($problem.Code)). See $LogPath"
        }
        Start-Sleep -Milliseconds 500
    } while ($true)
}

function Test-InstalledAppProcess {
    param($Candidate, [string] $Root, [string] $Executable)
    if (-not $Candidate.ExecutablePath) { return $false }
    $candidatePath = [System.IO.Path]::GetFullPath($Candidate.ExecutablePath)
    $appPath = Join-Path $Root $Executable
    $backendPath = Join-Path $Root 'resources\backend\selp-agent-backend.exe'
    if ($candidatePath.Equals($appPath, [StringComparison]::OrdinalIgnoreCase) -or
        $candidatePath.Equals($backendPath, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    if ([IO.Path]::GetFileName($candidatePath) -notmatch '^pythonw?\.exe$' -or
        $Candidate.CommandLine -notmatch '\bspeech_service\b') { return $false }
    # New speech workers identify their exact package path in the bootstrap.
    $command = $Candidate.CommandLine.Replace('\\', '\').Replace('/', '\')
    $package = Join-Path $Root 'resources\backend\_internal\speech_service'
    if ($command.IndexOf($package + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
    # Older speech workers live outside the installation but may have loaded
    # its DLLs through the old cwd/sys.path. Match actual module ownership,
    # never kill all Python processes or another installation's speech worker.
    $process = Get-Process -Id $Candidate.ProcessId -ErrorAction SilentlyContinue
    if (-not $process) { return $false }
    foreach ($module in $process.Modules) {
        if ($module.FileName.StartsWith($Root + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Get-InstalledAppProcesses {
    param([string] $Root, [string] $Executable)
    # Explicit executable paths avoid stopping another install, the development
    # instance, an installer saved here, or unrelated Python/Electron programs.
    $snapshot = @(Get-CimInstance -ClassName Win32_Process -Property ProcessId, ExecutablePath, Name, CommandLine)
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
                Write-InstallLog "Stopping installation-owned PID $($current.ProcessId): $($current.ExecutablePath)"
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
        Write-InstallLog "Checking installation: $InstallDir"
        Invoke-InstalledAppShutdown -Root $InstallDir -Executable $AppExecutable
        if ($CheckFiles) { Wait-InstalledAppFiles -Root $InstallDir -Uninstaller $UninstallerExecutable }
        Write-InstallLog "Installation ready: $InstallDir"
        exit 0
    } catch {
        Write-InstallLog "FAILED: $($_.Exception.Message)"
        Write-Output $_.Exception.Message
        exit 1
    }
}
