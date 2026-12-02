# syntax=docker/dockerfile:1.7

# ---------------------------------------------------------------- miniapp
FROM node:24-slim AS miniapp
WORKDIR /build
COPY miniapp/package.json miniapp/package-lock.json* ./
RUN npm ci
COPY miniapp/ ./
RUN npm run build

# ------------------------------------------------------------------- deps
FROM python:3.11-slim AS deps
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --locked --no-install-project --no-dev

# --------------------------------------------------------------- runtime
FROM python:3.11-slim AS runtime
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

RUN apt-get update \
  && apt-get install -y --no-install-recommends curl tini \
  && rm -rf /var/lib/apt/lists/* \
  && useradd --create-home --uid 10001 signal

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app
COPY --from=deps /app/.venv /app/.venv
COPY pyproject.toml uv.lock alembic.ini README.md ./
COPY alembic/ ./alembic/
COPY src/ ./src/
COPY scripts/ ./scripts/
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --from=miniapp /src/api/static/miniapp/ ./src/api/static/miniapp/

RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev \
  && chmod +x /usr/local/bin/entrypoint.sh \
  && chown -R signal:signal /app

USER signal
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD curl -fsS http://localhost:8080/api/v1/health/ready || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["signal-trader"]
