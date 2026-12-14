FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/backend FASTEMBED_CACHE_PATH=/app/models

# Dependencies first, so code edits don't re-download them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Bake the embedding model (~130 MB) into the image: a free instance has no persistent disk,
# and downloading it on every cold start would add a minute and a network dependency.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"

COPY backend ./backend
COPY data/master.json data/policy.md data/labels.json ./data/
COPY data/samples ./data/samples
COPY data/llm_cache.jsonl* ./data/
COPY eval ./eval

# Unprivileged user; it must be able to read the baked model's cache files.
RUN useradd --create-home --uid 10001 app && chown -R app /app/models
USER app
ENV HF_HUB_OFFLINE=1

# --proxy-headers: behind Render's proxy, the per-IP limits must see the client's address.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
