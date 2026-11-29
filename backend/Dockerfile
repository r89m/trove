FROM python:3.13-slim

# Pango and a font are what WeasyPrint needs to render label PDFs.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

# A fixed uv version: a floating tag would invalidate every layer below (and re-download the model).
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" DATA_DIR=/data STATIC_ROOT=/static

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# The search model is baked into the image, so the container never needs the internet.
ENV SEARCH_MODEL=BAAI/bge-small-en-v1.5 SEARCH_MODEL_DIR=/opt/search-model
RUN python -c "import os; from fastembed import TextEmbedding; TextEmbedding(os.environ['SEARCH_MODEL'], cache_dir=os.environ['SEARCH_MODEL_DIR'])" \
 && chmod -R a+rX /opt/search-model
ENV HF_HUB_OFFLINE=1
COPY . .

RUN useradd --uid 1000 --create-home app && mkdir -p /data /static && chown app:app /data /static
USER app
VOLUME ["/data", "/static"]
EXPOSE 8000
CMD ["./entrypoint.sh"]
