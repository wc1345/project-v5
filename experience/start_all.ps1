# Start V5 local services with health gates (5432 / 5433 -> 8771 MCP -> 8787 experience).
# Usage:  .\experience\start_all.ps1
# PG 5432 is the pg17 service (do not stop/start without admin); 5433 belongs to Docker Yuxi.
param()
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$platform = Split-Path -Parent $here
$root = Split-Path -Parent $platform
$v5 = Join-Path $root 'v5'
$py = Join-Path $root '.venv\Scripts\python.exe'

function Test-Tcp([int]$Port) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { $r = $c.BeginConnect('127.0.0.1', $Port, $null, $null); if (-not $r.AsyncWaitHandle.WaitOne(800)) { return $false }; $c.EndConnect($r); return $true }
    catch { return $false } finally { $c.Close() }
}
function Wait-Tcp([int]$Port, [int]$Seconds = 30) {
    $t = Get-Date
    while (((Get-Date) - $t).TotalSeconds -lt $Seconds) { if (Test-Tcp $Port) { return $true }; Start-Sleep -Milliseconds 500 }
    return $false
}

$down = @()
if (-not (Test-Tcp 5432)) { $down += '5432(v5 PG / pg17 service)' }
if (-not (Test-Tcp 5433)) { $down += '5433(Yuxi PG / Docker)' }

if (-not (Test-Tcp 8771)) {
    $log = Join-Path $v5 'data\v5\logs'
    New-Item -ItemType Directory -Force -Path $log | Out-Null
    Start-Process -FilePath $py -ArgumentList 'tools\mcp_server_v5.py' -WorkingDirectory $v5 -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $log 'mcp_8771.out.log') -RedirectStandardError (Join-Path $log 'mcp_8771.err.log') | Out-Null
    if (Wait-Tcp 8771 30) { "started 8771 MCP" } else { "FAILED 8771 MCP (see $log\mcp_8771.err.log)"; exit 1 }
} else { "8771 already up" }

if (-not (Test-Tcp 8787)) {
    & (Join-Path $here 'start.ps1') | Out-Host
    if (Wait-Tcp 8787 30) {
        try {
            $h = Invoke-WebRequest -Uri 'http://127.0.0.1:8787/api/health' -UseBasicParsing -TimeoutSec 8
            "started 8787 experience: $($h.Content)"
        } catch { "8787 up but health failed: $($_.Exception.Message)" }
    } else { "FAILED 8787 experience (see $here\logs\experience.err.log)"; exit 1 }
} else { "8787 already up" }

if ($down.Count -gt 0) { "WARN down: $($down -join ', ')"; exit 2 }
"all services up"
