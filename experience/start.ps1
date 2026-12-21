# Start experience service in background. Usage: .\experience\start.ps1 [-Port 8787]
param([int]$Port = 8787)
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$platform = Split-Path -Parent $here
$projectRoot = Split-Path -Parent $platform
$localPy = Join-Path $platform ".venv\Scripts\python.exe"
$siblingPy = Join-Path $projectRoot ".venv\Scripts\python.exe"
$py = if ($env:V5_PYTHON) { $env:V5_PYTHON } elseif (Test-Path -LiteralPath $localPy) { $localPy } else { $siblingPy }
if (-not (Test-Path $py)) { throw "python not found: $py (set V5_PYTHON)" }
$logDir = Join-Path $here "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$pidFile = Join-Path $logDir "experience.pid"
if (Test-Path $pidFile) {
    $old = Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($old -and (Get-Process -Id $old -ErrorAction SilentlyContinue)) {
        "already running (pid $old); run stop.ps1 first"; exit 0
    }
}
$env:PYTHONIOENCODING = "utf-8"
$env:V5_BFF_PORT = "$Port"
$p = Start-Process -FilePath $py -ArgumentList "-m", "experience.server" -WorkingDirectory $platform `
    -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logDir "experience.out.log") `
    -RedirectStandardError (Join-Path $logDir "experience.err.log")
Set-Content -Path $pidFile -Value $p.Id -Encoding ascii
"started pid $($p.Id) on http://127.0.0.1:$Port (logs in $logDir)"
