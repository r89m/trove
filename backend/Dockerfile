FROM python:3.13-slim

# Pango and a font are what WeasyPrint needs to render label PDFs.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" DATA_DIR=/data STATIC_ROOT=/static

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .

RUN useradd --uid 1000 --create-home app && mkdir -p /data /static && chown app:app /data /static
USER app
VOLUME ["/data", "/static"]
EXPOSE 8000
CMD ["./entrypoint.sh"]
