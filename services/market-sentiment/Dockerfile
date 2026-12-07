# syntax=docker/dockerfile:1
FROM pytorch/pytorch:2.15.0-cuda13.2-cudnn9-runtime
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

WORKDIR /app

# Inherit base image's PyTorch 2.15.0, CUDA 13.2, and cuDNN 9 into /app/.venv.
RUN uv venv --system-site-packages /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src"

RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install fastapi uvicorn transformers

COPY src /app/src

EXPOSE 8000
CMD ["uvicorn", "market_sentiment.main:app", "--host", "0.0.0.0", "--port", "8000"]
