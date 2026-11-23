$ErrorActionPreference = 'Stop'
$backend = 'C:\Users\USER\Desktop\App_dashboard\backend'
$python = Join-Path $backend '.venv\Scripts\python.exe'
$script = Join-Path $backend 'erp_auto_sync_rolling.py'
$logs = Join-Path $backend 'local_data\sync_logs'
# Keep false until SQL has been installed AND a supervised --apply run succeeds.
$EnableProductionApply = $true

New-Item -ItemType Directory -Path $logs -Force | Out-Null
$log = Join-Path $logs ('rolling_sync_' + (Get-Date -Format 'yyyyMMdd') + '.log')
$mutex = [System.Threading.Mutex]::new($false, 'Local\FadnaErpAutoSync')
$locked = $false
try {
    $locked = $mutex.WaitOne(0)
    if (-not $locked) {
        Add-Content $log "$(Get-Date -Format o) SKIPPED: another sync is running"
        exit 0
    }
    if (-not (Test-Path $python)) { throw 'Python virtualenv executable not found' }
    if (-not (Test-Path $script)) { throw 'Rolling sync script not found' }
    Set-Location $backend
    Add-Content $log "$(Get-Date -Format o) START; PRODUCTION_APPLY=$EnableProductionApply"
    $arguments = @('-u', $script)
    if ($EnableProductionApply) { $arguments += '--apply' }
    & $python @arguments 2>&1 | Out-File -FilePath $log -Append -Encoding utf8
    $code = $LASTEXITCODE
    Add-Content $log "$(Get-Date -Format o) EXIT_CODE=$code"
    if ($code -ne 0) { exit $code }
} catch {
    Add-Content $log "$(Get-Date -Format o) FAILED: $($_.Exception.Message)"
    exit 1
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
