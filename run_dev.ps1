# Starts Postgres (Docker), the API (:8000) and the dashboard (:8501) from one terminal. Ctrl+C stops all of it.
# Usage:  .\run_dev.ps1            (add -Seed to load the offline demo run first)
param([switch]$Seed)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$key = (Select-String -Path .env -Pattern '^API_KEY=').Line.Split('=', 2)[1]
$env:FAISS_INDEX_PATH = "$env:TEMP\kb.index"   # the default /data/faiss path only works in Docker
$env:API_BASE_URL = "http://localhost:8000"
$env:API_KEY = $key

docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres
if ($Seed) { python -m scripts.seed_demo_data }

$api = Start-Process python -ArgumentList '-m', 'uvicorn', 'api.main:create_app', '--factory', '--port', '8000' -PassThru -NoNewWindow
try {
    foreach ($i in 1..60) {  # the embedding model takes a while to load
        Start-Sleep 2
        try { Invoke-RestMethod http://localhost:8000/health -TimeoutSec 3 | Out-Null; break } catch { if ($api.HasExited) { throw "API exited, see the output above" } }
    }
    Write-Host "`nDashboard: http://localhost:8501   API docs: http://localhost:8000/docs`n"
    Start-Process "http://localhost:8501"   # headless below: skips Streamlit's first-run email prompt, which blocks forever
    python -m streamlit run dashboard/app.py --server.port 8501 --server.headless true --browser.gatherUsageStats false
}
finally {
    if (-not $api.HasExited) { Stop-Process -Id $api.Id -Force }
    Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
}
