# Production-ready контейнер серверної частини EnergyMonitor (FastAPI + Python 3.14 + uv)
FROM python:3.14-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

WORKDIR /app

# Встановлення uv та системних залежностей для healthcheck
COPY --from=ghcr.io/astral-sh/uv:0.7 /uv /uvx /bin/
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl tzdata \
    && rm -rf /var/lib/apt/lists/*

# Встановлення залежностей проєкту (окремий шар для кешування Docker)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Копіювання вихідного коду та конфігурації міграцій Alembic
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY entrypoint.sh ./entrypoint.sh

# Створення непривілейованого користувача та каталогів для бекапів і сертифікатів
RUN addgroup --system energymon \
    && adduser --system --ingroup energymon energymon \
    && mkdir -p /app/backups /app/certs \
    && sed -i 's/\r$//' /app/entrypoint.sh \
    && chmod +x /app/entrypoint.sh \
    && chown -R energymon:energymon /app

USER energymon

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/api/v1/health || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
