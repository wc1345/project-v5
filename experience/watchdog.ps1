# Watchdog: probe and restart 8771/8787 if down; append one line to logs\watchdog.log.
# Register (admin not needed for user task, ask first): schtasks /Create /TN "V5-watchdog" /SC MINUTE /MO 5 /TR "powershell -NoProfile -ExecutionPolicy Bypass -File E:\项目\platform\experience\watchdog.ps1"
$ErrorActionPreference = 'Continue'
$here = $PSScriptRoot
$logDir = Join-Path $here 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
try {
    $out = & (Join-Path $here 'start_all.ps1') 2>&1 | Out-String
    Add-Content -Path (Join-Path $logDir 'watchdog.log') -Value "$ts $($out.Trim().Replace("`r",'').Replace("`n",' | '))" -Encoding UTF8
} catch {
    Add-Content -Path (Join-Path $logDir 'watchdog.log') -Value "$ts ERROR $($_.Exception.Message)" -Encoding UTF8
}
