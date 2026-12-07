import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI

from market_signal.aggregator import compute_signal
from market_signal.config import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("market_signal")


class SignalState:
    def __init__(self) -> None:
        self.raw_signal: float | None = None
        self.smoothed_signal: float | None = None
        self.components: dict[str, Any] = {}
        self.data_mode: str | None = None
        self.data_date: str | None = None
        self.updated_at: str | None = None
        self.poll_lock = asyncio.Lock()


state = SignalState()


async def _fetch_json(client: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    try:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Failed to fetch %s: %s", url, exc)
        return None


def _snapshot() -> dict[str, Any]:
    return {
        "raw_signal": state.raw_signal,
        "smoothed_signal": state.smoothed_signal,
        "components": state.components,
        "data_mode": state.data_mode,
        "data_date": state.data_date,
        "updated_at": state.updated_at,
    }


async def poll_once(client: httpx.AsyncClient) -> dict[str, Any]:
    async with state.poll_lock:
        sentiment_payload, indices_payload = await asyncio.gather(
            _fetch_json(client, settings.sentiment_url),
            _fetch_json(client, settings.indices_url),
        )

        raw_signal, components = compute_signal(
            sentiment_payload, indices_payload, settings
        )
        state.components = components
        now = datetime.now(UTC)
        state.updated_at = now.isoformat()
        if indices_payload:
            state.data_mode = indices_payload.get("mode") or "live"
            state.data_date = (
                indices_payload.get("historical_date") or now.date().isoformat()
            )

        if raw_signal is not None:
            state.raw_signal = raw_signal
            if state.smoothed_signal is None:
                state.smoothed_signal = raw_signal
            else:
                alpha = settings.ema_alpha
                state.smoothed_signal = round(
                    alpha * raw_signal + (1.0 - alpha) * state.smoothed_signal, 4
                )

            logger.info(
                "Signal=%+.4f (raw=%+.4f) | mode=%s date=%s",
                state.smoothed_signal,
                state.raw_signal,
                state.data_mode or "unknown",
                state.data_date or "n/a",
            )

        return _snapshot()


async def _poll_loop(client: httpx.AsyncClient, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await poll_once(client)
        except Exception:
            logger.exception("Unexpected error during market signal poll cycle")
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=settings.poll_interval_seconds
            )
        except TimeoutError:
            continue


@asynccontextmanager
async def lifespan(app: FastAPI):
    client = httpx.AsyncClient(timeout=settings.http_timeout_seconds)
    app.state.http_client = client
    stop_event = asyncio.Event()
    task = asyncio.create_task(_poll_loop(client, stop_event))
    try:
        yield
    finally:
        stop_event.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await client.aclose()


app = FastAPI(title="JungleTicker Market Signal", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "smoothed_signal": state.smoothed_signal,
        "data_mode": state.data_mode,
        "data_date": state.data_date,
        "updated_at": state.updated_at,
    }


@app.get("/signal")
def get_signal() -> dict[str, Any]:
    return _snapshot()


@app.post("/poll")
async def trigger_poll() -> dict[str, Any]:
    return await poll_once(app.state.http_client)
