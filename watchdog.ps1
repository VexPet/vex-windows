# Vex guardian: relaunch pet.py after an unexpected exit. No loop spam.
# A clean Quit writes quit.flag so we do not immediately restart.
# VexPet.bat (Startup) deletes a stale quit.flag before launching us.
$ErrorActionPreference = 'SilentlyContinue'
$App = Split-Path -Parent $MyInvocation.MyCommand.Path
$Save = Join-Path $env:LOCALAPPDATA 'Vex'
$Quit = Join-Path $Save 'quit.flag'
$Log = Join-Path $Save 'crash.log'
$Launch = Join-Path $App 'launch.bat'
$MutexName = 'Global\VexPetWatchdogMutex'

if (-not (Test-Path $Save)) { New-Item -ItemType Directory -Path $Save | Out-Null }

$created = $false
$mutex = New-Object System.Threading.Mutex($false, $MutexName)
try {
    $has = $mutex.WaitOne(0)
} catch [System.Threading.AbandonedMutexException] {
    $has = $true
} catch {
    $has = $false
}
if (-not $has) { exit 0 }

function Pet-Running {
    $procs = @()
    $procs += @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'")
    $procs += @(Get-CimInstance Win32_Process -Filter "Name='python.exe'")
    $procs | Where-Object { $_.CommandLine -like '*pet.py*' } | Select-Object -First 1
}

function Log-Line([string]$msg) {
    $ts = Get-Date -Format 'yyyy-MM-ddTHH:mm:ss'
    Add-Content -Path $Log -Value "[$ts] watchdog: $msg"
}

$delay = 4
$okSince = $null
Log-Line "guardian started (pid=$PID)"
try {
    while ($true) {
        if (Test-Path $Quit) {
            $okSince = $null
            Start-Sleep -Seconds 8
            continue
        }
        $p = Pet-Running
        if ($p) {
            if (-not $okSince) { $okSince = Get-Date }
            if (((Get-Date) - $okSince).TotalSeconds -gt 45) { $delay = 4 }
            Start-Sleep -Seconds 6
            continue
        }
        $okSince = $null
        if (Test-Path $Quit) { continue }
        Log-Line "pet.py not running; relaunching in ${delay}s"
        Start-Sleep -Seconds $delay
        if (Test-Path $Quit) { continue }
        if (Pet-Running) { continue }
        Start-Process -FilePath $Launch -WorkingDirectory $App -WindowStyle Minimized
        $delay = [Math]::Min(($delay * 2), 60)
        Start-Sleep -Seconds 8
    }
} finally {
    try { $mutex.ReleaseMutex() | Out-Null } catch {}
    try { $mutex.Dispose() } catch {}
}
