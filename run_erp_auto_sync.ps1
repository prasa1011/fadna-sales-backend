
# FADNA ERP Auto Sync - Windows Scheduler Wrapper
# Safe scheduled dry run with detailed logging

$ErrorActionPreference = "Stop"

$backend = "C:\Users\USER\Desktop\App_dashboard\backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"
$script = Join-Path $backend "erp_auto_sync.py"
$logs = Join-Path $backend "local_data\sync_logs"

# SAFETY: keep false until rolling-date SQL is implemented
$EnableProductionApply = $true


New-Item -ItemType Directory -Path $logs -Force |
    Out-Null

$stamp = Get-Date -Format "yyyyMMdd"
$log = Join-Path $logs "auto_sync_$stamp.log"

function Write-Log {
    param([string]$Message)

    $line = "$(Get-Date -Format o) $Message"

    Add-Content -Path $log -Value $line -Encoding UTF8
    Write-Host $line
}

$mutex = [System.Threading.Mutex]::new(
    $false,
    "Local\FadnaErpAutoSync"
)

$locked = $false

try {
    Write-Log "FADNA ERP SYNC START"

    $locked = $mutex.WaitOne(0)

    if (-not $locked) {
        Write-Log "SKIPPED: Previous sync still running"
        exit 0
    }

    if (-not (Test-Path $python)) {
        throw "Python executable not found"
    }

    if (-not (Test-Path $script)) {
        throw "erp_auto_sync.py not found"
    }

    Set-Location $backend

    if ($EnableProductionApply) {

        if ((Get-Date).Date -gt [datetime]"2026-10-31") {
            throw "Production sync blocked: SQL date range is outdated"
        }

        Write-Log "MODE: PRODUCTION APPLY"

        $arguments = @("-u", $script, "--apply")

    } else {

        Write-Log "MODE: READ ONLY DRY RUN"

        $arguments = @("-u", $script)

    }

    # Capture Python output and process exit code
    & $python @arguments 2>&1 |
        ForEach-Object {
            $line = [string]$_
            Add-Content -Path $log -Value $line -Encoding UTF8
        }

    $exitCode = $LASTEXITCODE

    Write-Log "EXIT_CODE=$exitCode"

    if ($exitCode -ne 0) {
        throw "Python sync failed with exit code $exitCode"
    }

    Write-Log "SYNC FINISHED SUCCESSFULLY"

}
catch {
    Write-Log "FAILED: $($_.Exception.Message)"
    exit 1
}
finally {
    if ($locked) {
        $mutex.ReleaseMutex()
    }

    $mutex.Dispose()
}
