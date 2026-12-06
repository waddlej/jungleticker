# syntax=docker/dockerfile:1
FROM python:3.12-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Install dependencies only, cached by BuildKit until pyproject.toml changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --no-install-project --no-dev \
    && find /app/.venv -type d -name "__pycache__" -exec rm -rf {} +

FROM python:3.12-slim-trixie
WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY src /app/src
COPY assets /app/assets

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    SOUNDS_DIR="/app/assets/sounds"

EXPOSE 8004
CMD ["uvicorn", "sound_player.main:app", "--host", "0.0.0.0", "--port", "8004"]
