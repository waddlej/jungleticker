import asyncio
import logging
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, Query

from stock_anomalies.archive import init_db, load_day_batches, save_bars
from stock_anomalies.config import settings
from stock_anomalies.detector import AnomalyDetector, AnomalyEvent
from stock_anomalies.fetcher import (
    StockBar,
    fetch_historical_bars,
    fetch_live_bars,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("stock_anomalies")


class AnomalyState:
    def __init__(self) -> None:
        self.mode: str = "live"
        self.historical_date: str | None = None
        self.simulated_time: str | None = None
        self.replay_cycle: int = 0
        self.latest_bars: dict[str, dict[str, Any]] = {}
        self.anomalies: deque[dict[str, Any]] = deque(
            maxlen=settings.max_anomaly_history
        )
        self.triggers_sent: int = 0
        self.last_poll_at: str | None = None
        self.detector = AnomalyDetector(settings)
        self.poll_lock = asyncio.Lock()

    def reset(self) -> None:
        self.detector.reset()
        self.latest_bars.clear()
        self.anomalies.clear()
        self.triggers_sent = 0
        self.last_poll_at = None


state = AnomalyState()


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


async def _fetch_json(client: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("Failed to fetch %s: %s", url, exc)
        return None


async def _fetch_sp500_pct(client: httpx.AsyncClient) -> float | None:
    payload = await _fetch_json(client, settings.indices_url)
    if not payload:
        return None
    if payload.get("mode") != state.mode:
        return None
    if (
        state.mode == "replay"
        and payload.get("historical_date") != state.historical_date
    ):
        return None
    for item in payload.get("indices") or []:
        if (item.get("symbol") or "").upper() == "^GSPC":
            pct = item.get("percent_change")
            return float(pct) if pct is not None else None
    return None


async def _send_trigger(
    client: httpx.AsyncClient,
    event: AnomalyEvent,
    timestamp: str | None = None,
) -> bool:
    headers: dict[str, str] = {}
    if settings.trigger_api_key:
        headers["X-API-Key"] = settings.trigger_api_key
    body = {
        "polarity": event.polarity,
        "symbol": event.symbol,
        "reason": event.reason,
        "volume": event.volume,
        "timestamp": timestamp or event.timestamp,
    }
    try:
        resp = await client.post(settings.trigger_url, json=body, headers=headers)
        resp.raise_for_status()
        state.triggers_sent += 1
        return True
    except httpx.HTTPError as exc:
        logger.warning("Failed to send trigger to %s: %s", settings.trigger_url, exc)
        return False


async def _process_bar(
    client: httpx.AsyncClient,
    bar: StockBar,
    sp500_pct: float | None,
    now_dt: datetime,
) -> list[AnomalyEvent]:
    state.latest_bars[bar.symbol] = asdict(bar)
    events = state.detector.evaluate(bar, sp500_pct, now_dt)
    for ev in events:
        event_ts = now_dt.isoformat() if state.mode == "live" else ev.timestamp
        state.anomalies.appendleft({**asdict(ev), "timestamp": event_ts})
        logger.info(
            "Anomaly [%s] %s (%s): %s",
            ev.polarity,
            ev.symbol,
            ev.anomaly_type,
            ev.reason,
        )
        await _send_trigger(client, ev, timestamp=event_ts)
    return events


async def _download_day_watchlist(
    client: httpx.AsyncClient, historical_date: str
) -> list[dict[str, Any]]:
    sem = asyncio.Semaphore(4)

    async def _one(sym: str) -> list[StockBar]:
        async with sem:
            return await fetch_historical_bars(
                client,
                sym,
                historical_date,
                interval=settings.historical_interval,
            )

    results = await asyncio.gather(*(_one(sym) for sym in settings.watchlist))
    all_bars: list[StockBar] = [bar for group in results for bar in group]
    if all_bars and settings.database_url:
        await asyncio.to_thread(
            save_bars,
            settings.database_url,
            historical_date,
            all_bars,
            settings.historical_interval,
        )
        cached = await asyncio.to_thread(
            load_day_batches, settings.database_url, historical_date
        )
        if cached:
            return cached

    by_ts: dict[str, list[dict[str, Any]]] = {}
    for bar in sorted(all_bars, key=lambda b: (b.bar_timestamp, b.symbol)):
        by_ts.setdefault(bar.bar_timestamp, []).append(asdict(bar))
    return [
        {"recorded_at": ts, "historical_date": historical_date, "bars": bars}
        for ts, bars in by_ts.items()
    ]


async def poll_live_once(client: httpx.AsyncClient) -> int:
    async with state.poll_lock:
        sp500_pct = await _fetch_sp500_pct(client)
        sem = asyncio.Semaphore(4)

        async def _one(sym: str) -> list[StockBar]:
            async with sem:
                return await fetch_live_bars(
                    client, sym, interval=settings.historical_interval
                )

        results = await asyncio.gather(*(_one(sym) for sym in settings.watchlist))
        now_dt = datetime.now(UTC)
        fired = 0
        for bars in results:
            if not bars:
                continue
            latest = bars[-1]
            prev_ts = (state.latest_bars.get(latest.symbol) or {}).get("bar_timestamp")
            if prev_ts == latest.bar_timestamp:
                continue
            # Warm rolling history on first sight without firing historical triggers
            if prev_ts is None and len(bars) > 1:
                for hist_bar in bars[:-1]:
                    state.detector._returns.setdefault(
                        hist_bar.symbol,
                        deque(maxlen=settings.zscore_window),
                    ).append(hist_bar.bar_return_pct)
                    if hist_bar.volume > 0:
                        state.detector._volumes.setdefault(
                            hist_bar.symbol,
                            deque(maxlen=settings.zscore_window),
                        ).append(hist_bar.volume)
            events = await _process_bar(client, latest, sp500_pct, now_dt)
            fired += len(events)

        state.last_poll_at = now_dt.isoformat()
        return fired


async def _poll_loop(client: httpx.AsyncClient, stop_event: asyncio.Event) -> None:
    auto_fetched_dates: set[str] = set()
    cached_date: str | None = None
    cached_records: list[tuple[datetime, dict[str, Any]]] = []
    synced_cycle: int | None = None
    last_sim_time: datetime | None = None
    applied_idx = 0
    last_live_poll_mono: float | None = None

    while not stop_event.is_set():
        clock_data = await _fetch_json(client, settings.time_service_url)
        if clock_data:
            clock_mode = clock_data.get("mode") or "live"
            clock_date = clock_data.get("historical_date")
            if clock_mode != state.mode or clock_date != state.historical_date:
                state.mode = clock_mode
                state.historical_date = None if clock_mode == "live" else clock_date
                state.reset()
                auto_fetched_dates.clear()
                cached_date = None
                cached_records = []
                synced_cycle = None
                last_sim_time = None
                applied_idx = 0
                last_live_poll_mono = None
                logger.info(
                    "Mode changed -> mode=%s date=%s; state reset",
                    state.mode,
                    state.historical_date,
                )
            state.simulated_time = (
                clock_data.get("simulated_time") if clock_mode == "replay" else None
            )
            state.replay_cycle = (
                int(clock_data.get("replay_cycle") or 0)
                if clock_mode == "replay"
                else 0
            )

        if state.mode == "replay" and state.historical_date:
            target_date = state.historical_date
            if cached_date != target_date or not cached_records:
                raw_records = (
                    await asyncio.to_thread(
                        load_day_batches, settings.database_url, target_date
                    )
                    if settings.database_url
                    else []
                )
                if not raw_records and target_date not in auto_fetched_dates:
                    logger.info(
                        "Downloading %s stock bars for %d watchlist symbols...",
                        target_date,
                        len(settings.watchlist),
                    )
                    raw_records = await _download_day_watchlist(client, target_date)
                    if raw_records:
                        auto_fetched_dates.add(target_date)

                if not raw_records:
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                    except TimeoutError:
                        pass
                    continue

                epoch_start = datetime.min.replace(tzinfo=UTC)
                cached_records = [
                    (
                        _parse_iso_utc(rec.get("recorded_at")) or epoch_start,
                        rec,
                    )
                    for rec in raw_records
                ]
                cached_date = target_date
                synced_cycle = None
                last_sim_time = None
                applied_idx = 0

            sim_time = _parse_iso_utc(state.simulated_time)
            if sim_time is not None:
                is_new_cycle = (
                    synced_cycle is None
                    or state.replay_cycle != synced_cycle
                    or (last_sim_time is not None and sim_time < last_sim_time)
                )
                if is_new_cycle:
                    state.reset()
                    synced_cycle = state.replay_cycle
                    applied_idx = 0
                    logger.info(
                        "Synced stock-anomalies replay cycle=%d date=%s (ticks=%d)",
                        synced_cycle,
                        target_date,
                        len(cached_records),
                    )
                last_sim_time = sim_time

                if applied_idx < len(cached_records):
                    due: list[tuple[datetime, dict[str, Any]]] = []
                    while applied_idx < len(cached_records):
                        rec_ts, record = cached_records[applied_idx]
                        if rec_ts > sim_time:
                            break
                        due.append((rec_ts, record))
                        applied_idx += 1

                    if due:
                        sp500_pct = await _fetch_sp500_pct(client)
                        async with state.poll_lock:
                            # Silently warm up detector on skipped catch-up ticks;
                            # only fire triggers on the most recent due tick.
                            for rec_ts, record in due[:-1]:
                                for raw_bar in record.get("bars") or []:
                                    bar = StockBar(**raw_bar)
                                    state.latest_bars[bar.symbol] = asdict(bar)
                                    state.detector.evaluate(bar, sp500_pct, rec_ts)
                            latest_ts, latest_record = due[-1]
                            for raw_bar in latest_record.get("bars") or []:
                                bar = StockBar(**raw_bar)
                                await _process_bar(client, bar, sp500_pct, latest_ts)
                            state.last_poll_at = datetime.now(UTC).isoformat()

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=2.0)
            except TimeoutError:
                pass
            continue

        # Live mode
        now_mono = asyncio.get_running_loop().time()
        if (
            last_live_poll_mono is None
            or (now_mono - last_live_poll_mono) >= settings.poll_interval_seconds
        ):
            try:
                await poll_live_once(client)
            except Exception:
                logger.exception("Unexpected error during stock-anomalies poll")
            last_live_poll_mono = asyncio.get_running_loop().time()

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
        except TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.database_url:
        await asyncio.to_thread(init_db, settings.database_url)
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


app = FastAPI(title="JungleTicker Stock Anomalies", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": state.mode,
        "historical_date": state.historical_date,
        "watchlist_count": len(settings.watchlist),
        "anomalies_recorded": len(state.anomalies),
        "triggers_sent": state.triggers_sent,
        "last_poll_at": state.last_poll_at,
    }


@app.get("/anomalies")
def get_anomalies(
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    items = list(state.anomalies)[:limit]
    return {"count": len(items), "anomalies": items}


@app.get("/watchlist")
def get_watchlist() -> dict[str, Any]:
    return {
        "count": len(settings.watchlist),
        "symbols": settings.watchlist,
        "latest": state.latest_bars,
    }


@app.post("/poll")
async def trigger_poll() -> dict[str, Any]:
    fired = await poll_live_once(app.state.http_client)
    return {"triggers_fired": fired, "last_poll_at": state.last_poll_at}
