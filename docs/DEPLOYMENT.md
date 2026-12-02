# Deployment Guide

## Local (verified)

Prerequisites: Python 3.12+ (tested 3.13), Node 20+ (tested 20.18; Vite recommends 20.19+).

```powershell
# Windows
.\start.ps1
```
```bash
# macOS / Linux / Git Bash
./start.sh
```
The script creates `.venv`, installs pinned dependencies, generates the dataset (`data/`), builds the frontend, copies `.env.example` → `.env`, and starts `http://127.0.0.1:8000`. The first OCR call loads ONNX models (bundled with the `rapidocr` wheel; nothing is downloaded at runtime).

Demo logins (non-production only): `manager@invoiceiq.demo / Manager@123`, `clerk@… / Clerk@123`, `admin@… / Admin@123`, `viewer@… / Viewer@123`.

Development mode with hot reload:
```bash
cd backend && ../.venv/Scripts/python -m uvicorn app.main:app --reload --port 8000
cd frontend && npm run dev          # http://localhost:5173 (proxies /api to :8000)
```

Tests: `cd backend && python -m pytest` · evaluation: `python scripts/evaluate.py` · UI smoke: `python scripts/ui_smoke.py` (needs `pip install playwright && playwright install chromium`).

## Docker (written, NOT verified: Docker was unavailable on the dev machine)

```bash
cp .env.example .env      # set JWT_SECRET; APP_ENV=demo for a demo deployment
docker compose up --build -d
open http://localhost:8000
```
The image is multi-stage: Node builds the SPA; Python 3.12-slim runs it as non-root, with OCR models warmed at build time and the dataset generated inside the image. The data volume `/app/backend/data` holds SQLite and documents.

## Hosting options

| Platform | Fit | Notes |
|---|---|---|
| **Render / Railway** (Docker web service + persistent disk) | Good | One service; attach a 1 GB disk at `/app/backend/data`; 1–2 GB RAM for OCR |
| **Fly.io** | Good | `fly launch` with the Dockerfile; volume for data; scale workers later as a separate process group |
| VM (EC2/GCE/Azure) + Docker | Good | Full control; put Caddy/nginx in front for TLS |
| Vercel/Netlify (serverless) | Poor | Long OCR jobs, background workers and a persistent disk don't fit serverless |

Requirements that drive the choice: a long-running process (worker threads), a persistent disk (SQLite + documents), ~1–2 GB RAM for ONNX OCR, and outbound IMAPS/HTTPS.

### Remaining manual steps for a live URL
1. Push the repo to GitHub; create the Docker service on the chosen platform.
2. Set env vars: `APP_ENV=demo`, a long random `JWT_SECRET`, `CORS_ORIGINS=https://<your-app>`, optionally `ANTHROPIC_API_KEY`, and the `IMAP_*` settings for the test mailbox.
3. Attach a persistent volume at `/app/backend/data`.
4. Verify `GET /api/health` → `{"status":"ok"}`, then run one Demo center scenario.

## Email setup (Gmail test mailbox)
1. Create a dedicated Gmail account (e.g. `ap-invoices-test@…`); enable 2-Step Verification.
2. Create an **App Password** (Google Account → Security → App passwords).
3. `.env`: `IMAP_HOST=imap.gmail.com`, `IMAP_USER=…`, `IMAP_PASSWORD=<app password>`, `IMAP_ENABLED=true`, `IMAP_POLL_SECONDS=30`.
4. Restart. Email inbox page → "Poll mailbox now", or wait for the auto-poll. Send a test email with `data/invoices/01_happy_sharma_office.pdf` attached.
5. Outbound stays `EMAIL_MODE=sandbox` unless `SMTP_*` and `EMAIL_ALLOWLIST` are set and `EMAIL_MODE=live`.

## Operations
- Health: `GET /api/health` (DB, worker threads, queue depth). The Docker HEALTHCHECK uses it.
- Logs: JSON lines on stdout with `request_id`; pipeline events carry a run `correlation_id` (searchable in the audit trail).
- Graceful shutdown: uvicorn `--timeout-graceful-shutdown 25`; the worker stops claiming jobs and lets running jobs finish; interrupted jobs are re-queued at the next start.
- Backup: `sqlite3 backend/data/invoiceiq.db ".backup backup.db"` plus `backend/data/storage/`. Restore = stop, replace, start.
- Demo reset: Demo center → "Reset demo data" (admin; disabled in production).
