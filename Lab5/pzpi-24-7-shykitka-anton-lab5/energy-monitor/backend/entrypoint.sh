#!/usr/bin/env sh
set -eu

echo "[EnergyMonitor] Applying Alembic database migrations..."
uv run --no-sync alembic upgrade head

echo "[EnergyMonitor] Starting FastAPI server on 0.0.0.0:8000..."
exec uv run --no-sync uvicorn app.main:app \
    --host 0.0.0.0 \
    --port 8000 \
    --proxy-headers \
    --forwarded-allow-ips="*"
