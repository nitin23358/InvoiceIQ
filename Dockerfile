# ---------- stage 1: build the React frontend
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- stage 2: Python API + worker
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt
# Pre-download OCR models at build time so runtime needs no network access
RUN python -c "from rapidocr import RapidOCR; RapidOCR()"
COPY backend/ backend/
COPY data/generate_dataset.py data/generate_dataset.py
COPY --from=web /web/dist frontend/dist
RUN python data/generate_dataset.py && mkdir -p backend/data && chown -R app:app /app
USER app
WORKDIR /app/backend
# Defaults that keep the whole app, including OCR, inside 512 MB of memory. Every value can be overridden.
ENV APP_ENV=demo CORS_ORIGINS= WORKER_THREADS=1 OCR_THREADS=1 OCR_DET_MAX_SIDE=1280 OCR_STRIPS=3 OCR_PRELOAD=true MAX_IMAGE_MEGAPIXELS=25     OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MALLOC_ARENA_MAX=2
# Hosts such as Render set PORT; 8000 is the local default
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8000')+'/api/health')" || exit 1
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --timeout-graceful-shutdown 8"]
