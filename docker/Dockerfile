# Base images are configurable: some VPS networks cannot reach Docker Hub's
# manifest endpoint but can reach a mirror. The defaults are the canonical
# names; a deployment may pass public.ecr.aws/docker/library/... instead.
ARG PYTHON_IMAGE=python:3.11-slim
ARG NODE_IMAGE=node:24-slim

# ---------------------------------------------------------------- miniapp
FROM ${NODE_IMAGE} AS miniapp
WORKDIR /build
COPY miniapp/package.json miniapp/package-lock.json* ./
RUN npm ci
COPY miniapp/ ./
RUN npm run build

# ------------------------------------------------------------------- deps
FROM ${PYTHON_IMAGE} AS deps
# From PyPI rather than a ghcr.io image: one registry fewer, and the GitHub
# blob CDN is the flakiest hop some VPS networks have.
RUN pip install --no-cache-dir "uv==0.13.1"
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --locked --no-install-project --no-dev

# --------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
COPY --from=deps /usr/local/bin/uv /usr/local/bin/uv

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
