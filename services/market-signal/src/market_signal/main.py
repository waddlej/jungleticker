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
        self.simulated_time: str | None = None
        self.replay_cycle: int = 0
        self.time_scale: float = 1.0
        self.updated_at: str | None = None
        self.component_fingerprints: dict[str, Any] = {}
        self.component_ages: dict[str, float] = {}
        self.last_poll_time: datetime | None = None
        self.poll_lock = asyncio.Lock()


state = SignalState()


def _extract_fingerprints(
    sentiment_payload: dict[str, Any] | None,
    indices_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    sentiment_fp: Any = None
    if sentiment_payload and sentiment_payload.get("sentiment_score") is not None:
        sentiment_fp = (
            sentiment_payload.get("scored_at"),
            sentiment_payload.get("sentiment_score"),
        )

    indices = (indices_payload or {}).get("indices") or []
    equity_items: list[tuple[str, Any, Any]] = []
    vix_fp: Any = None
    for item in indices:
        symbol = (item.get("symbol") or "").upper()
        pct = item.get("percent_change")
        if pct is None:
            continue
        if symbol == "^VIX":
            vix_fp = (item.get("updated_at"), pct)
        else:
            equity_items.append((symbol, item.get("updated_at"), pct))

    equities_fp: Any = tuple(sorted(equity_items)) if equity_items else None
    return {
        "sentiment": sentiment_fp,
        "equities": equities_fp,
        "vix": vix_fp,
    }


def _extract_time_scale(
    time_payload: dict[str, Any] | None,
    indices_payload: dict[str, Any] | None,
) -> float:
    for payload in (time_payload, indices_payload):
        if not payload:
            continue
        raw = payload.get("time_scale")
        if raw is not None:
            try:
                scale = float(raw)
                if scale >= 0:
                    return scale
            except (TypeError, ValueError):
                pass
    return 1.0


def _update_component_ages(
    sentiment_payload: dict[str, Any] | None,
    indices_payload: dict[str, Any] | None,
    now: datetime,
    time_payload: dict[str, Any] | None = None,
) -> dict[str, float]:
    time_scale = _extract_time_scale(time_payload, indices_payload)
    dt_wall = (
        max(0.0, (now - state.last_poll_time).total_seconds())
        if state.last_poll_time is not None
        else 0.0
    )
    state.last_poll_time = now
    state.time_scale = time_scale
    dt_scaled = dt_wall * time_scale

    fingerprints = _extract_fingerprints(sentiment_payload, indices_payload)
    ages: dict[str, float] = {}
    for key, fp in fingerprints.items():
        if fp is None:
            ages[key] = 0.0
            continue
        if (
            state.component_fingerprints.get(key) != fp
            or key not in state.component_ages
        ):
            state.component_fingerprints[key] = fp
            state.component_ages[key] = 0.0
        else:
            state.component_ages[key] += dt_scaled
        ages[key] = state.component_ages[key]
    return ages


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
        "simulated_time": state.simulated_time,
        "replay_cycle": state.replay_cycle,
        "time_scale": state.time_scale,
        "updated_at": state.updated_at,
    }


async def poll_once(client: httpx.AsyncClient) -> dict[str, Any]:
    async with state.poll_lock:
        sentiment_payload, indices_payload, time_payload = await asyncio.gather(
            _fetch_json(client, settings.sentiment_url),
            _fetch_json(client, settings.indices_url),
            _fetch_json(client, settings.time_service_url),
        )

        now = datetime.now(UTC)

        clock_source = time_payload or indices_payload
        if clock_source:
            new_mode = clock_source.get("mode") or "live"
            new_date = clock_source.get("historical_date") or now.date().isoformat()
            new_cycle = int(clock_source.get("replay_cycle") or 0)
            if (
                new_mode != state.data_mode
                or new_date != state.data_date
                or new_cycle != state.replay_cycle
            ):
                state.component_ages.clear()
                state.component_fingerprints.clear()
                state.smoothed_signal = None
            state.data_mode = new_mode
            state.data_date = new_date
            state.simulated_time = clock_source.get("simulated_time")
            state.replay_cycle = new_cycle

        component_ages = _update_component_ages(
            sentiment_payload, indices_payload, now, time_payload=time_payload
        )

        raw_signal, components = compute_signal(
            sentiment_payload,
            indices_payload,
            settings,
            component_ages=component_ages,
        )
        state.components = components
        state.updated_at = now.isoformat()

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
        wait_seconds = (
            min(2.0, float(settings.poll_interval_seconds))
            if state.data_mode == "replay"
            else float(settings.poll_interval_seconds)
        )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=wait_seconds)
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
