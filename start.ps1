# One-command local start (Windows PowerShell): .\start.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python -m pip install -q -r backend\requirements.txt
if (-not (Test-Path data\manifest.json)) { .\.venv\Scripts\python data\generate_dataset.py }
if (-not (Test-Path frontend\dist\index.html)) { Push-Location frontend; npm install --no-audit --no-fund; npm run build; Pop-Location }
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
Set-Location backend
Write-Host "InvoiceIQ running at http://127.0.0.1:8000  (demo login: manager@invoiceiq.demo / Manager@123)"
..\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
