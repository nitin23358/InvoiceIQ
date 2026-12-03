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

## Docker

```bash
docker build -t invoiceiq .
docker run -p 8000:8000 -e JWT_SECRET=<long random text> -e ADMIN_PASSWORD=<private password> invoiceiq
```
Or `cp .env.example .env`, set the values and run `docker compose up --build -d`; this also keeps the data in a volume.

The image is multi-stage: Node builds the web app; Python 3.12-slim runs it as a non-root user. OCR models and the demo documents are inside the image. Only `libglib2.0-0` and `libgomp1` are needed from the system (no Tesseract or Poppler). The server listens on `0.0.0.0` and on `$PORT` (8000 if unset). The GitHub workflow builds the image and runs `scripts/deploy_check.py` against it with 512 MB of memory and 0.1 CPU.

## Render

One Docker web service serves the API and the web app from the same address, so there is no frontend URL or CORS setting to configure. `render.yaml` contains the complete setup.

**Blueprint (recommended):** New > Blueprint > connect the repository > Deploy Blueprint.

**By hand:** New > Web Service > connect the repository:

| Field | Value |
|---|---|
| Language | Docker |
| Branch | `main` |
| Region | Singapore |
| Compute plan | Free |
| Dockerfile Path | `./Dockerfile` |
| Build Command, Start Command, Docker Command | leave empty (the Dockerfile contains them) |
| Health check path | `/api/health` |

| Environment variable | Value |
|---|---|
| `APP_ENV` | `demo` |
| `JWT_SECRET` | long random text (Generate) |
| `ADMIN_PASSWORD` | a private password, for the owner only |
| `LOGIN_RATE_PER_MINUTE` | `30` |
| `MAX_UPLOAD_MB` | `10` |

Do not set `PORT` (Render provides it), `DATABASE_URL` or `CORS_ORIGINS`. `ANTHROPIC_API_KEY` is optional; on a public demo every visitor's upload would be charged to it.

After the deploy: `python scripts/deploy_check.py https://<app>.onrender.com --admin-password <ADMIN_PASSWORD>`. It resets the demo data before and after.

### Public demo access
The sign-in page offers the manager, clerk and read-only accounts. With `ADMIN_PASSWORD` set, the admin account (demo reset, rule changes) is not listed and its published password does not work. Visitors share one set of data, so nobody should upload real invoices. No email is sent (`EMAIL_MODE=sandbox`).

### Free plan limits
- **Data is temporary.** There is no persistent disk: the database is created and seeded again after every deploy, restart or sleep. To keep data, use a paid plan with a disk mounted at `/app/backend/data` (the mount must be writable for user id 10001).
- **Sleep.** The service stops after 15 minutes without traffic; the next visit takes a minute or more.
- **CPU.** 0.1 CPU makes scanned documents slow (minutes, not seconds). Digital PDFs stay quick.
- **Memory.** 512 MB. The image sets `OCR_THREADS=1`, `OCR_DET_MAX_SIDE=1280`, `OCR_STRIPS=3` (a page is read in three strips), `OCR_PRELOAD=true`, `WORKER_THREADS=1` and `MAX_IMAGE_MEGAPIXELS=25`. Text detection runs on a smaller copy of the page; reading still uses full resolution. Result with these settings: 50/50 evaluation decisions and 59/59 random scans fully correct (seeds 777 and 2027).
- **Email.** Outbound SMTP ports are blocked.

## Other hosts
Railway, Fly.io or a VM can run the same image. Serverless platforms (Vercel, Netlify) do not fit: the app needs a long-running process.

## Email setup (Gmail test mailbox)
1. Create a dedicated Gmail account (e.g. `ap-invoices-test@…`); enable 2-Step Verification.
2. Create an **App Password** (Google Account → Security → App passwords).
3. `.env`: `IMAP_HOST=imap.gmail.com`, `IMAP_USER=…`, `IMAP_PASSWORD=<app password>`, `IMAP_ENABLED=true`, `IMAP_POLL_SECONDS=30`.
4. Restart. Email inbox page → "Poll mailbox now", or wait for the auto-poll. Send a test email with `data/invoices/01_happy_sharma_office.pdf` attached.
5. Outbound stays `EMAIL_MODE=sandbox` unless `SMTP_*` and `EMAIL_ALLOWLIST` are set and `EMAIL_MODE=live`.

## Operations
- Health: `GET /api/health` (DB, worker threads, queue depth). The Docker HEALTHCHECK uses it.
- Logs: JSON lines on stdout with `request_id`; pipeline events carry a run `correlation_id` (searchable in the audit trail).
- Graceful shutdown: uvicorn `--timeout-graceful-shutdown 8`; the worker stops claiming jobs and lets running jobs finish; interrupted jobs are re-queued at the next start.
- Backup: `sqlite3 backend/data/invoiceiq.db ".backup backup.db"` plus `backend/data/storage/`. Restore = stop, replace, start.
- Demo reset: Demo center → "Reset demo data" (admin; disabled in production).
