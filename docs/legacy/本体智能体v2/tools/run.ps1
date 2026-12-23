param(
    [int]$Port = 8011
)

$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root "..\ai企业\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$env:KG_DB = Join-Path $root "data\db\ai_company_v2.db"
# 对话走中转站 deepseek-v4.1-flash；综合回答默认开启，可用 KG_LLM_ENABLED=0 关闭
if (-not $env:KG_LLM_ENABLED) { $env:KG_LLM_ENABLED = "1" }
if (-not $env:KG_LLM_SYNTH) { $env:KG_LLM_SYNTH = "1" }
# 智能体慢路径默认开启；需要回退快路径时显式设 KG_AGENT=0
if (-not $env:KG_AGENT) { $env:KG_AGENT = "1" }
# 精排：只在长问题（>KG_RERANK_MIN_LEN 字）触发，并保留 RRF Top1；
# 分差触发（KG_RERANK_REL_GAP）默认关闭，评测脚本会显式开 KG_RERANK_GAP_TRIGGER=1
if (-not $env:RERANK_ENABLED) { $env:RERANK_ENABLED = "1" }
if (-not $env:RERANK_MODEL) { $env:RERANK_MODEL = "BAAI/bge-reranker-v2-m3" }
if (-not $env:KG_RERANK_MIN_LEN) { $env:KG_RERANK_MIN_LEN = "40" }
if (-not $env:KG_RERANK_KEEP_TOP) { $env:KG_RERANK_KEEP_TOP = "1" }
Push-Location $root
try {
    Write-Host "启动 本体智能体v2 -> http://127.0.0.1:$Port/ui"
    & $py -m uvicorn dsh.main:app --host 0.0.0.0 --port $Port
} finally {
    Pop-Location
}
