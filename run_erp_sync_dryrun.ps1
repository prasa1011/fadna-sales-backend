# FADNA ERP scheduled dry run (never modifies Supabase)
$ErrorActionPreference = 'Stop'
$base = 'C:\Users\USER\Desktop\App_dashboard\backend'
$python = Join-Path $base '.venv\Scripts\python.exe'
$script = Join-Path $base 'erp_auto_sync.py'
$logs = Join-Path $base 'local_data\sync_logs'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
$lockPath = Join-Path $logs 'erp_sync.lock'
$logPath = Join-Path $logs ('dryrun_' + (Get-Date -Format 'yyyyMMdd') + '.log')
$lock = $null
try {
    # Exclusive file lock prevents overlapping scheduled runs.
    $lock = [System.IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
} catch [System.IO.IOException] {
    Add-Content -Path $logPath -Value "$(Get-Date -Format o) SKIPPED: previous sync still running"
    exit 0
}
try {
    if (-not (Test-Path $python) -or -not (Test-Path $script)) {
        throw 'Python executable or erp_auto_sync.py not found'
    }
    Add-Content -Path $logPath -Value "$(Get-Date -Format o) START dry-run"
    Push-Location $base
    try {
        & $python -u $script 2>&1 | Out-File -FilePath $logPath -Append -Encoding utf8
        $exitCode = $LASTEXITCODE
    } finally { Pop-Location }
    Add-Content -Path $logPath -Value "$(Get-Date -Format o) END code=$exitCode"
    exit $exitCode
} catch {
    Add-Content -Path $logPath -Value "$(Get-Date -Format o) ERROR: $($_.Exception.Message)"
    exit 1
} finally {
    if ($lock) { $lock.Dispose() }
}
