import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query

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


class IndicesState:
    def __init__(self) -> None:
        self.quotes: dict[str, IndexQuote] = {}
        self.last_poll_at: str | None = None
        self.mode: str = (
            "replay"
            if settings.replay_mode
            else ("historical" if settings.historical_date else "live")
        )
        self.active_historical_date: str | None = settings.historical_date
        self.replayed_batches: int = 0
        self.poll_lock = asyncio.Lock()


state = IndicesState()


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
    effective_date = (
        historical_date if historical_date is not None else settings.historical_date
    )
    if effective_date:
        parse_iso_date(effective_date)
        effective_interval = interval or settings.historical_interval

        async with state.poll_lock:
            batches, from_cache = await _fetch_or_load_historical(
                client,
                effective_date,
                interval=effective_interval,
                refresh=refresh,
            )
            latest_quotes: list[dict[str, Any]] = []
            if batches:
                latest_quotes = _apply_quote_dicts(batches[-1]["quotes"])

            state.mode = "historical"
            state.active_historical_date = effective_date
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
        state.mode = "live"
        state.active_historical_date = None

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
            state.mode = "replay"
            state.active_historical_date = record.get("historical_date")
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


async def _poll_loop(client: httpx.AsyncClient, stop_event: asyncio.Event) -> None:
    if settings.replay_mode:
        auto_fetched = False
        while not stop_event.is_set():
            records = (
                await asyncio.to_thread(
                    load_day_batches,
                    settings.database_url,
                    settings.historical_date,
                )
                if settings.database_url
                else []
            )
            if not records and settings.historical_date and not auto_fetched:
                auto_fetched = True
                logger.info(
                    "Date %s not found in PostgreSQL; downloading once for replay...",
                    settings.historical_date,
                )
                try:
                    records, _ = await _fetch_or_load_historical(
                        client,
                        settings.historical_date,
                        interval=settings.historical_interval,
                    )
                except Exception:
                    logger.exception(
                        "Failed to auto-download %s for replay",
                        settings.historical_date,
                    )
            if not records:
                logger.warning(
                    "No replay records found in PostgreSQL for date=%s; waiting...",
                    settings.historical_date,
                )
                try:
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=settings.replay_interval_seconds
                    )
                except TimeoutError:
                    continue
                continue

            for idx, record in enumerate(records):
                if stop_event.is_set():
                    break
                async with state.poll_lock:
                    applied = _apply_quote_dicts(record.get("quotes") or [])
                    state.mode = "replay"
                    state.active_historical_date = record.get("historical_date")
                    state.replayed_batches += 1
                    logger.info(
                        "Replay tick %d/%d applied %d quotes (ts=%s)",
                        idx + 1,
                        len(records),
                        len(applied),
                        record.get("recorded_at"),
                    )
                try:
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=settings.replay_interval_seconds
                    )
                except TimeoutError:
                    continue

            if not settings.replay_loop:
                break
        return

    while not stop_event.is_set():
        try:
            await poll_once(client)
        except Exception:
            logger.exception("Unexpected error during market index poll cycle")
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=settings.poll_interval_seconds
            )
        except TimeoutError:
            continue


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


app = FastAPI(title="JungleTicker Market Indices", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "indices_configured": len(settings.index_symbols),
        "indices_loaded": len(state.quotes),
        "database_configured": bool(settings.database_url),
        "replay_mode": settings.replay_mode,
        "replayed_batches": state.replayed_batches,
        "last_poll_at": state.last_poll_at,
    }


@app.get("/indices")
def get_indices() -> dict[str, Any]:
    items = [
        asdict(state.quotes[sym])
        for sym in settings.index_symbols
        if sym in state.quotes
    ]
    return {
        "mode": state.mode,
        "historical_date": state.active_historical_date,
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
        "historical_date": state.active_historical_date,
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
