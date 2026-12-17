# Academic Recovery — local starter (staging DB, API 8001 + UI 5176)
#
# Why this exists: the API picks its database from ACADEMIC_DB_PATH at
# startup (code default is the same staging DB). Setting it explicitly here
# guarantees every terminal/restart behaves identically regardless of any
# ambient environment. Account creation does NOT happen here: students
# self-register in the browser, the first administrator uses the in-browser
# First-Time Setup page (or -Provision below as a recovery path).
# UI port 5176 is permanent (vite.config.ts port + strictPort).
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\start_local.ps1
#   powershell -ExecutionPolicy Bypass -File .\start_local.ps1 -Provision
#     (-Provision runs the interactive admin provisioning in THIS terminal,
#      with the staging DB env already set — then starts the servers.)
param([switch]$Provision)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$DbPath = Join-Path $Root "staging\staging_academic.db"
$Py = Join-Path $Root "backend\.venv\Scripts\python.exe"

# 1) Provision first if asked (correct DB guaranteed by the env below).
$env:ACADEMIC_DB_PATH = $DbPath
if ($Provision) {
    Push-Location (Join-Path $Root "backend")
    try {
        & $Py -m app.provision_admin --username admin --full-name "Administrator"
        if ($LASTEXITCODE -ne 0) { throw "provision_admin failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
}

# 2) Stop anything already listening on 8001/5174(old)/5176 (tree kill).
foreach ($port in @(8001, 5174, 5176)) {
    $c = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) {
        $parent = (Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)").ParentProcessId
        if ($parent) { taskkill /PID $parent /T /F | Out-Null }
    }
}
Start-Sleep -Seconds 2

# 3) API on 8001 — via cmd "set" so the env var is guaranteed in the child.
$cmdLine = "set ACADEMIC_DB_PATH=$DbPath && `"$Py`" -m uvicorn app.main:app --host 127.0.0.1 --port 8001"
$api = Start-Process -FilePath "cmd.exe" -ArgumentList "/c", $cmdLine `
    -WorkingDirectory (Join-Path $Root "backend") `
    -RedirectStandardOutput (Join-Path $Root "staging\api.log") `
    -RedirectStandardError (Join-Path $Root "staging\api.err.log") `
    -WindowStyle Hidden -PassThru
$api.Id | Out-File (Join-Path $Root "staging\api.pid") -Encoding ascii

# 4) UI on 5176 (permanent) — proxy target pinned to the API above.
$env:VITE_PROXY_TARGET = "http://127.0.0.1:8001"
$vite = Start-Process -FilePath "npm.cmd" -ArgumentList "run", "dev", "--", "--port", "5176", "--strictPort" `
    -WorkingDirectory (Join-Path $Root "frontend") `
    -RedirectStandardOutput (Join-Path $Root "staging\vite.log") `
    -RedirectStandardError (Join-Path $Root "staging\vite.err.log") `
    -WindowStyle Hidden -PassThru
$vite.Id | Out-File (Join-Path $Root "staging\vite.pid") -Encoding ascii

Start-Sleep -Seconds 7
try {
    $h = (Invoke-WebRequest http://127.0.0.1:8001/api/health -UseBasicParsing -TimeoutSec 10).Content
    Write-Host "API 8001: $h"
} catch {
    Write-Host "API health check FAILED: $($_.Exception.Message) — see staging\api.err.log"
}
try {
    $u = Invoke-WebRequest http://localhost:5176/ -UseBasicParsing -TimeoutSec 10
    Write-Host "UI 5176: HTTP $($u.StatusCode)"
} catch {
    Write-Host "UI check FAILED: $($_.Exception.Message) — see staging\vite.err.log"
}
Write-Host "DB in use: $DbPath"
Write-Host "Open:      http://localhost:5176"
