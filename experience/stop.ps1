# Stop the experience service (kills the whole process tree). Usage: .\experience\stop.ps1
$here = $PSScriptRoot
$pidFile = Join-Path $here "logs\experience.pid"
if (Test-Path $pidFile) {
    $p = Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($p -and (Get-Process -Id $p -ErrorAction SilentlyContinue)) {
        & taskkill /PID $p /T /F | Out-Null
        "stopped pid $p (tree)"
    } else {
        "no running process for pid $p"
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
} else {
    "no pid file"
}
