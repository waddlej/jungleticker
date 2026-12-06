# syntax=docker/dockerfile:1
FROM python:3.12-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Install third-party dependencies only, using a persistent BuildKit uv cache.
# Strip build-only headers, static libs, tests, and triton (only needed for torch.compile).
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --no-install-project --no-dev \
    && rm -rf /app/.venv/lib/python3.12/site-packages/triton* \
              /app/.venv/lib/python3.12/site-packages/torch/include \
              /app/.venv/lib/python3.12/site-packages/torch/test \
              /app/.venv/lib/python3.12/site-packages/torch/testing \
              /app/.venv/lib/python3.12/site-packages/nvidia/*/include \
    && find /app/.venv -name "*.a" -delete \
    && find /app/.venv -type d -name "__pycache__" -exec rm -rf {} +

FROM python:3.12-slim-trixie
WORKDIR /app

# Cached independently from app source so code edits don't re-copy the multi-GB .venv.
COPY --from=builder /app/.venv /app/.venv
COPY src /app/src

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src"

EXPOSE 8000
CMD ["uvicorn", "market_sentiment.main:app", "--host", "0.0.0.0", "--port", "8000"]
