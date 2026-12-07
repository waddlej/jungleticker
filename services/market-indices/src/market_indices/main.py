import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from market_indices.archive import (
    init_db,
    list_archived_dates,
    load_day_batches,
    save_bars,
)
from market_indices.config import settings
from market_indices.fetcher import (
    IndexQuote,
    fetch_historical_bars,
    fetch_index,
    parse_iso_date,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("market_indices")


class ModePayload(BaseModel):
    mode: Literal["live", "replay"]
    historical_date: str | None = None
    replay_interval_seconds: float | None = Field(default=None, ge=0.1, le=300.0)


class IndicesState:
    def __init__(self) -> None:
        self.quotes: dict[str, IndexQuote] = {}
        self.last_poll_at: str | None = None
        self.mode: str = (
            "replay" if (settings.replay_mode or settings.historical_date) else "live"
        )
        self.active_historical_date: str | None = settings.historical_date
        self.replay_interval_seconds: float = settings.replay_interval_seconds
        self.mode_version: int = 0
        self.wake_event: asyncio.Event | None = None
        self.replayed_batches: int = 0
        self.simulated_time: str | None = None
        self.replay_cycle: int = 0
        self.time_scale: float = 1.0
        self.poll_lock = asyncio.Lock()


state = IndicesState()


async def _wait_interruptible(
    stop_event: asyncio.Event,
    wake_event: asyncio.Event,
    timeout: float,
) -> bool:
    """Wait up to timeout seconds; return True if interrupted by stop or mode change."""
    if stop_event.is_set() or wake_event.is_set():
        return True
    stop_task = asyncio.create_task(stop_event.wait())
    wake_task = asyncio.create_task(wake_event.wait())
    done, pending = await asyncio.wait(
        {stop_task, wake_task},
        timeout=timeout,
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    return bool(done)


def _apply_quote_dicts(quote_dicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    applied: list[dict[str, Any]] = []
    for item in quote_dicts:
        quote = IndexQuote(
            symbol=item["symbol"],
            name=item["name"],
            price=float(item["price"]),
            previous_close=float(item["previous_close"]),
            change=float(item["change"]),
            percent_change=float(item["percent_change"]),
            currency=item.get("currency", "USD"),
            market_state=item.get("market_state", "REPLAY"),
            updated_at=item.get("updated_at") or datetime.now(UTC).isoformat(),
            historical_date=item.get("historical_date"),
        )
        state.quotes[quote.symbol] = quote
        applied.append(asdict(quote))
    state.last_poll_at = datetime.now(UTC).isoformat()
    return applied


async def _fetch_or_load_historical(
    client: httpx.AsyncClient,
    historical_date: str,
    interval: str,
    refresh: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Return (batches, from_cache) for a historical date."""
    if settings.database_url and not refresh:
        cached = await asyncio.to_thread(
            load_day_batches, settings.database_url, historical_date
        )
        if cached:
            logger.info(
                "Loaded %d cached ticks for %s from PostgreSQL (skipping Yahoo Finance)",
                len(cached),
                historical_date,
            )
            return cached, True

    results = await asyncio.gather(
        *(
            fetch_historical_bars(client, sym, historical_date, interval=interval)
            for sym in settings.index_symbols
        )
    )

    all_bars: list[IndexQuote] = []
    effective_interval = interval
    for bars, used_interval in results:
        all_bars.extend(bars)
        effective_interval = used_interval

    if all_bars and settings.database_url:
        await asyncio.to_thread(
            save_bars,
            settings.database_url,
            historical_date,
            all_bars,
            effective_interval,
        )
        batches = await asyncio.to_thread(
            load_day_batches, settings.database_url, historical_date
        )
        if batches:
            return batches, False

    by_ts: dict[str, list[dict[str, Any]]] = {}
    for bar in sorted(all_bars, key=lambda b: (b.updated_at, b.symbol)):
        by_ts.setdefault(bar.updated_at, []).append(asdict(bar))
    return (
        [
            {
                "recorded_at": ts,
                "mode": "historical",
                "historical_date": historical_date,
                "quotes": quotes,
            }
            for ts, quotes in by_ts.items()
        ],
        False,
    )


async def poll_once(
    client: httpx.AsyncClient,
    historical_date: str | None = None,
    interval: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    if historical_date:
        parse_iso_date(historical_date)
        effective_interval = interval or settings.historical_interval

        async with state.poll_lock:
            batches, from_cache = await _fetch_or_load_historical(
                client,
                historical_date,
                interval=effective_interval,
                refresh=refresh,
            )
            latest_quotes: list[dict[str, Any]] = []
            if batches:
                latest_quotes = _apply_quote_dicts(batches[-1]["quotes"])

            return {
                "from_cache": from_cache,
                "ticks_available": len(batches),
                "indices": latest_quotes,
            }

    async with state.poll_lock:
        results = await asyncio.gather(
            *(fetch_index(client, sym) for sym in settings.index_symbols)
        )

        valid_quotes: list[IndexQuote] = []
        updated: list[dict[str, Any]] = []
        for quote in results:
            if quote is not None:
                state.quotes[quote.symbol] = quote
                valid_quotes.append(quote)
                updated.append(asdict(quote))
                logger.info(
                    "%s (%s): %.2f (%+.2f%%)",
                    quote.symbol,
                    quote.name,
                    quote.price,
                    quote.percent_change,
                )

        now = datetime.now(UTC)
        state.last_poll_at = now.isoformat()

        if valid_quotes and settings.fetch_log_enabled and settings.database_url:
            await asyncio.to_thread(
                save_bars,
                settings.database_url,
                now.date().isoformat(),
                valid_quotes,
                "live",
            )

        return {
            "from_cache": False,
            "ticks_available": 1 if updated else 0,
            "indices": updated,
        }


async def replay_records(
    historical_date: str | None = None,
    delay_seconds: float = 5.0,
    limit: int | None = None,
) -> dict[str, Any]:
    if not settings.database_url:
        return {"replayed_batches": 0, "quotes_applied": 0, "source": "none"}

    records = await asyncio.to_thread(
        load_day_batches,
        settings.database_url,
        historical_date,
        limit,
    )
    if not records:
        return {"replayed_batches": 0, "quotes_applied": 0, "source": "postgresql"}

    total_quotes = 0
    for idx, record in enumerate(records):
        async with state.poll_lock:
            applied = _apply_quote_dicts(record.get("quotes") or [])
            total_quotes += len(applied)
            state.replayed_batches += 1
            logger.info(
                "Replayed tick %d/%d (%d quotes, ts=%s) from postgresql",
                idx + 1,
                len(records),
                len(applied),
                record.get("recorded_at"),
            )
        if delay_seconds > 0 and idx < len(records) - 1:
            await asyncio.sleep(delay_seconds)

    return {
        "replayed_batches": len(records),
        "quotes_applied": total_quotes,
        "source": "postgresql",
    }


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


async def _fetch_clock(client: httpx.AsyncClient) -> dict[str, Any] | None:
    try:
        response = await client.get(settings.time_service_url)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug(
            "Unable to reach time-service at %s: %s", settings.time_service_url, exc
        )
        return None


async def _poll_loop(
    client: httpx.AsyncClient,
    stop_event: asyncio.Event,
    wake_event: asyncio.Event,
) -> None:
    last_version = -1
    auto_fetched_dates: set[str] = set()
    cached_date: str | None = None
    cached_records: list[tuple[datetime, dict[str, Any]]] = []
    synced_cycle: int | None = None
    last_sim_time: datetime | None = None
    applied_idx = 0
    last_live_poll_mono: float | None = None

    while not stop_event.is_set():
        wake_event.clear()
        version = state.mode_version
        if version != last_version:
            auto_fetched_dates.clear()
            cached_date = None
            cached_records = []
            synced_cycle = None
            last_sim_time = None
            applied_idx = 0
            last_live_poll_mono = None
            last_version = version

        clock_data = await _fetch_clock(client)
        if clock_data is not None:
            clock_mode = clock_data.get("mode") or "live"
            clock_date = clock_data.get("historical_date")
            if clock_mode != state.mode or clock_date != state.active_historical_date:
                state.mode = clock_mode
                state.active_historical_date = (
                    None if clock_mode == "live" else clock_date
                )
                cached_date = None
                cached_records = []
                synced_cycle = None
                last_sim_time = None
                applied_idx = 0
                last_live_poll_mono = None
            if clock_data.get("replay_interval_seconds") is not None:
                state.replay_interval_seconds = float(
                    clock_data["replay_interval_seconds"]
                )
            if clock_data.get("time_scale") is not None:
                state.time_scale = float(clock_data["time_scale"])
            state.simulated_time = (
                clock_data.get("simulated_time") if clock_mode == "replay" else None
            )
            state.replay_cycle = (
                int(clock_data.get("replay_cycle") or 0)
                if clock_mode == "replay"
                else 0
            )

        mode = state.mode
        target_date = state.active_historical_date

        if mode == "replay":
            if cached_date != target_date or not cached_records:
                raw_records = (
                    await asyncio.to_thread(
                        load_day_batches,
                        settings.database_url,
                        target_date,
                    )
                    if settings.database_url
                    else []
                )
                if (
                    not raw_records
                    and target_date
                    and target_date not in auto_fetched_dates
                ):
                    logger.info(
                        "Date %s not found in PostgreSQL; downloading once for replay...",
                        target_date,
                    )
                    try:
                        raw_records, _ = await _fetch_or_load_historical(
                            client,
                            target_date,
                            interval=settings.historical_interval,
                        )
                        if raw_records:
                            auto_fetched_dates.add(target_date)
                    except Exception:
                        logger.exception(
                            "Failed to auto-download %s for replay", target_date
                        )

                if not raw_records:
                    logger.warning(
                        "No replay records found in PostgreSQL for date=%s; waiting...",
                        target_date,
                    )
                    await _wait_interruptible(
                        stop_event, wake_event, min(5.0, state.replay_interval_seconds)
                    )
                    continue

                epoch_start = datetime.min.replace(tzinfo=UTC)
                cached_records = [
                    (_parse_iso_utc(rec.get("recorded_at")) or epoch_start, rec)
                    for rec in raw_records
                ]
                cached_date = target_date
                synced_cycle = None
                last_sim_time = None
                applied_idx = 0

            sim_time = _parse_iso_utc(state.simulated_time) if clock_data else None
            if sim_time is not None:
                # Synchronized replay driven by time-service
                is_new_cycle = (
                    synced_cycle is None
                    or state.replay_cycle != synced_cycle
                    or (last_sim_time is not None and sim_time < last_sim_time)
                )
                if is_new_cycle:
                    async with state.poll_lock:
                        state.quotes.clear()
                    synced_cycle = state.replay_cycle
                    applied_idx = 0
                    logger.info(
                        "Synced index replay cycle=%d date=%s (sim_time=%s, ticks=%d)",
                        synced_cycle,
                        target_date,
                        sim_time.isoformat(),
                        len(cached_records),
                    )
                last_sim_time = sim_time

                while applied_idx < len(cached_records):
                    rec_ts, record = cached_records[applied_idx]
                    if rec_ts > sim_time:
                        break
                    async with state.poll_lock:
                        applied = _apply_quote_dicts(record.get("quotes") or [])
                        state.replayed_batches += 1
                        logger.info(
                            "Replay cycle=%d tick %d/%d applied %d quotes (ts=%s)",
                            synced_cycle,
                            applied_idx + 1,
                            len(cached_records),
                            len(applied),
                            record.get("recorded_at"),
                        )
                    applied_idx += 1

                poll_step = max(0.5, min(2.0, state.replay_interval_seconds))
                await _wait_interruptible(stop_event, wake_event, poll_step)
                continue

            # Fallback local replay if time-service is unreachable
            async with state.poll_lock:
                state.replay_cycle += 1
                state.quotes.clear()
                state.simulated_time = None

            for idx, (_rec_ts, record) in enumerate(cached_records):
                if stop_event.is_set() or state.mode_version != version:
                    break
                async with state.poll_lock:
                    applied = _apply_quote_dicts(record.get("quotes") or [])
                    state.simulated_time = record.get("recorded_at")
                    state.replayed_batches += 1
                    logger.info(
                        "Replay cycle=%d tick %d/%d applied %d quotes (ts=%s)",
                        state.replay_cycle,
                        idx + 1,
                        len(cached_records),
                        len(applied),
                        state.simulated_time,
                    )
                if await _wait_interruptible(
                    stop_event, wake_event, state.replay_interval_seconds
                ):
                    break

            if (
                not settings.replay_loop
                and not stop_event.is_set()
                and state.mode_version == version
            ):
                await _wait_interruptible(stop_event, wake_event, 3600.0)
            continue

        now_mono = asyncio.get_running_loop().time()
        if (
            last_live_poll_mono is None
            or (now_mono - last_live_poll_mono) >= settings.poll_interval_seconds
        ):
            try:
                await poll_once(client)
            except Exception:
                logger.exception("Unexpected error during market index poll cycle")
            last_live_poll_mono = asyncio.get_running_loop().time()

        await _wait_interruptible(
            stop_event, wake_event, min(5.0, float(settings.poll_interval_seconds))
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.database_url:
        await asyncio.to_thread(init_db, settings.database_url)
    client = httpx.AsyncClient(timeout=settings.http_timeout_seconds)
    app.state.http_client = client
    stop_event = asyncio.Event()
    wake_event = asyncio.Event()
    state.wake_event = wake_event
    task = asyncio.create_task(_poll_loop(client, stop_event, wake_event))
    try:
        yield
    finally:
        stop_event.set()
        wake_event.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await client.aclose()


app = FastAPI(title="JungleTicker Market Indices", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "replay_interval_seconds": state.replay_interval_seconds,
        "indices_configured": len(settings.index_symbols),
        "indices_loaded": len(state.quotes),
        "database_configured": bool(settings.database_url),
        "replayed_batches": state.replayed_batches,
        "last_poll_at": state.last_poll_at,
    }


@app.get("/mode")
def get_mode() -> dict[str, Any]:
    return {
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "replay_interval_seconds": state.replay_interval_seconds,
        "simulated_time": state.simulated_time,
        "replay_cycle": state.replay_cycle,
    }


@app.post("/mode")
def set_mode(payload: ModePayload) -> dict[str, Any]:
    if payload.historical_date:
        try:
            parse_iso_date(payload.historical_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid historical_date {payload.historical_date!r}; expected YYYY-MM-DD",
            ) from exc

    state.mode = payload.mode
    state.active_historical_date = (
        None if payload.mode == "live" else payload.historical_date
    )
    if payload.mode == "live":
        state.simulated_time = None
        state.replay_cycle = 0
    if payload.replay_interval_seconds is not None:
        state.replay_interval_seconds = payload.replay_interval_seconds
    state.mode_version += 1
    if state.wake_event is not None:
        state.wake_event.set()

    logger.info(
        "Mode switched -> mode=%s historical_date=%s replay_interval=%.1fs",
        state.mode,
        state.active_historical_date,
        state.replay_interval_seconds,
    )
    return get_mode()


def _interval_to_seconds(interval: str | None) -> float:
    if not interval:
        return 300.0
    raw = interval.strip().lower()
    if raw.startswith("historical_"):
        raw = raw.removeprefix("historical_")
    unit = raw[-1:] if raw else ""
    try:
        qty = float(raw[:-1])
    except ValueError:
        return 300.0
    if qty <= 0:
        return 300.0
    if unit == "m":
        return qty * 60.0
    if unit == "h":
        return qty * 3600.0
    if unit == "d":
        return qty * 23400.0
    return 300.0


def _current_time_scale() -> tuple[float | None, float]:
    if state.mode != "replay" or state.replay_interval_seconds <= 0:
        return None, 1.0
    bar_interval: str | None = None
    for quote in state.quotes.values():
        if quote.market_state and quote.market_state.upper().startswith("HISTORICAL_"):
            bar_interval = quote.market_state
            break
    bar_seconds = _interval_to_seconds(bar_interval or settings.historical_interval)
    return bar_seconds, round(bar_seconds / state.replay_interval_seconds, 4)


@app.get("/indices")
def get_indices() -> dict[str, Any]:
    items = [
        asdict(state.quotes[sym])
        for sym in settings.index_symbols
        if sym in state.quotes
    ]
    bar_interval_seconds, time_scale = _current_time_scale()
    return {
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "replay_interval_seconds": (
            state.replay_interval_seconds if state.mode == "replay" else None
        ),
        "bar_interval_seconds": bar_interval_seconds,
        "time_scale": time_scale,
        "simulated_time": state.simulated_time if state.mode == "replay" else None,
        "replay_cycle": state.replay_cycle if state.mode == "replay" else 0,
        "count": len(items),
        "last_poll_at": state.last_poll_at,
        "indices": items,
    }


@app.get("/indices/{symbol}")
def get_index(symbol: str) -> dict[str, Any]:
    normalized = symbol.upper()
    quote = state.quotes.get(normalized) or state.quotes.get(symbol)
    if quote is None:
        raise HTTPException(status_code=404, detail=f"Index {symbol!r} not found")
    return asdict(quote)


@app.post("/poll")
async def trigger_poll(
    date: str | None = Query(
        default=None,
        description="Optional historical date (YYYY-MM-DD). Omit for live/default mode.",
    ),
    interval: str | None = Query(
        default=None,
        description="Intraday bar interval for recent dates (e.g. 5m, 15m, 1d).",
    ),
    refresh: bool = Query(
        default=False,
        description="Force re-download from Yahoo Finance even if date is in PostgreSQL.",
    ),
) -> dict[str, Any]:
    if date:
        try:
            parse_iso_date(date)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid date {date!r}; expected YYYY-MM-DD"
            ) from exc
    result = await poll_once(
        app.state.http_client,
        historical_date=date,
        interval=interval,
        refresh=refresh,
    )
    return {
        "mode": state.mode,
        "historical_date": date or state.active_historical_date,
        "from_cache": result["from_cache"],
        "ticks_available": result["ticks_available"],
        "updated_count": len(result["indices"]),
        "indices": result["indices"],
    }


@app.get("/archive/dates")
async def get_archived_dates() -> dict[str, Any]:
    if not settings.database_url:
        return {"database_configured": False, "dates": []}
    dates = await asyncio.to_thread(list_archived_dates, settings.database_url)
    return {"database_configured": True, "dates": dates}


@app.get("/fetch-log")
async def get_fetch_log(
    limit: int = Query(default=20, ge=1, le=500),
    date: str | None = Query(default=None, description="Filter by date (YYYY-MM-DD)."),
) -> dict[str, Any]:
    if not settings.database_url:
        return {"source": "none", "count": 0, "records": []}
    records = await asyncio.to_thread(
        load_day_batches,
        settings.database_url,
        date,
        limit,
    )
    return {
        "source": "postgresql",
        "count": len(records),
        "records": records,
    }


@app.post("/replay")
async def trigger_replay(
    date: str | None = Query(default=None, description="Date to replay (YYYY-MM-DD)."),
    delay_seconds: float = Query(default=5.0, ge=0.0, le=60.0),
    limit: int | None = Query(default=None, ge=1, le=500),
) -> dict[str, Any]:
    return await replay_records(
        historical_date=date,
        delay_seconds=delay_seconds,
        limit=limit,
    )
