# One image for Cloud Run: the React app is built first, then the Python API serves it on its own address.
# Build context is the repository root:  gcloud run deploy --source .

# --- 1. Build the web app (frontend/dist) ---
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- 2. The API, with the built web app next to it (config.FRONTEND_DIST looks in ../frontend/dist) ---
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    LOG_TO_FILE=false

WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt

COPY backend/ ./
COPY --from=web /web/dist /app/frontend/dist

RUN useradd --create-home app && chown -R app /app
USER app

# Cloud Run sets PORT. The proxy headers make the API see https and the real client address behind Google's front end.
CMD exec uvicorn main:app --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers --forwarded-allow-ips="*"
