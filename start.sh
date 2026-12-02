#!/usr/bin/env bash
# One-command local start (macOS/Linux/Git Bash): ./start.sh
set -euo pipefail
cd "$(dirname "$0")"
PY=python3; command -v $PY >/dev/null || PY=python
[ -d .venv ] || $PY -m venv .venv
VPY=.venv/bin/python; [ -x "$VPY" ] || VPY=.venv/Scripts/python
$VPY -m pip install -q -r backend/requirements.txt
[ -f data/manifest.json ] || $VPY data/generate_dataset.py
[ -f frontend/dist/index.html ] || (cd frontend && npm install --no-audit --no-fund && npm run build)
[ -f .env ] || cp .env.example .env
cd backend
echo "InvoiceIQ running at http://127.0.0.1:8000  (demo login: manager@invoiceiq.demo / Manager@123)"
exec ../$VPY -m uvicorn app.main:app --host 127.0.0.1 --port 8000
