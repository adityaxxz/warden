# Warden API image (D-17). Built by .github/workflows/deploy.yml, run by deploy/docker-compose.yml.
FROM python:3.12-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Dependencies first (cached layer), then the project itself.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project

COPY alembic.ini ./
COPY warden ./warden
RUN uv sync --locked --no-dev --no-editable

# Bake the gpt-oss tokenizer into the image so the server never downloads it at runtime.
RUN python -c "import tiktoken; tiktoken.get_encoding('o200k_harmony')"

RUN useradd --system --uid 10001 --home-dir /app warden \
    && mkdir -p /app/cassettes \
    && chown -R warden:warden /app/cassettes /opt/tiktoken

ARG GIT_SHA=dev
ENV GIT_SHA=${GIT_SHA} \
    CASSETTE_DIR=/app/cassettes

USER warden
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# One worker: the VM has about 1 GiB RAM, and DBOS runs its executors in-process.
# Proxy headers are trusted because only Caddy (same Docker network) can reach this port.
CMD ["uvicorn", "warden.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
