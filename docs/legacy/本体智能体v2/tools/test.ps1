$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root "..\ai企业\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

Push-Location $root
try {
    & $py dsh\run_all_tests.py @args
} finally {
    Pop-Location
}
