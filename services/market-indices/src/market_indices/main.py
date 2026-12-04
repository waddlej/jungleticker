import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query

from market_indices.config import settings
from market_indices.fetch_log import append_record, load_records
from market_indices.fetcher import IndexQuote, fetch_index, parse_iso_date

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
            if settings.replay_log_path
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


async def poll_once(
    client: httpx.AsyncClient,
    historical_date: str | None = None,
) -> list[dict[str, Any]]:
    effective_date = (
        historical_date if historical_date is not None else settings.historical_date
    )
    if effective_date:
        parse_iso_date(effective_date)

    async with state.poll_lock:
        results = await asyncio.gather(
            *(
                fetch_index(client, sym, historical_date=effective_date)
                for sym in settings.index_symbols
            )
        )

        updated: list[dict[str, Any]] = []
        for quote in results:
            if quote is not None:
                state.quotes[quote.symbol] = quote
                updated.append(asdict(quote))
                logger.info(
                    "%s (%s): %.2f (%+.2f%%)%s",
                    quote.symbol,
                    quote.name,
                    quote.price,
                    quote.percent_change,
                    f" [historical {quote.historical_date}]"
                    if quote.historical_date
                    else "",
                )

        now_iso = datetime.now(UTC).isoformat()
        state.last_poll_at = now_iso
        state.mode = "historical" if effective_date else "live"
        state.active_historical_date = effective_date

        if updated and settings.fetch_log_enabled:
            append_record(
                settings.fetch_log_path,
                {
                    "recorded_at": now_iso,
                    "mode": state.mode,
                    "historical_date": effective_date,
                    "quotes": updated,
                },
            )

        return updated


async def replay_records(
    log_path: str,
    historical_date: str | None = None,
    delay_seconds: float = 0.0,
    limit: int | None = None,
) -> dict[str, Any]:
    records = load_records(log_path, historical_date=historical_date, limit=limit)
    if not records:
        return {"replayed_batches": 0, "quotes_applied": 0, "log_path": log_path}

    total_quotes = 0
    for idx, record in enumerate(records):
        async with state.poll_lock:
            applied = _apply_quote_dicts(record.get("quotes") or [])
            total_quotes += len(applied)
            state.mode = "replay"
            state.active_historical_date = record.get("historical_date")
            state.replayed_batches += 1
            logger.info(
                "Replayed batch %d/%d (%d quotes, recorded_at=%s)",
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
        "log_path": log_path,
    }


async def _poll_loop(client: httpx.AsyncClient, stop_event: asyncio.Event) -> None:
    if settings.replay_log_path:
        while not stop_event.is_set():
            records = load_records(
                settings.replay_log_path, historical_date=settings.historical_date
            )
            if not records:
                logger.warning(
                    "Replay log %s has no matching records; waiting...",
                    settings.replay_log_path,
                )
                try:
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=settings.replay_interval_seconds
                    )
                except TimeoutError:
                    continue
                continue

            for record in records:
                if stop_event.is_set():
                    break
                async with state.poll_lock:
                    applied = _apply_quote_dicts(record.get("quotes") or [])
                    state.mode = "replay"
                    state.active_historical_date = record.get("historical_date")
                    state.replayed_batches += 1
                    logger.info(
                        "Replay applied %d quotes (recorded_at=%s)",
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
        "fetch_log_path": settings.fetch_log_path
        if settings.fetch_log_enabled
        else None,
        "replay_log_path": settings.replay_log_path,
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
) -> dict[str, Any]:
    if date:
        try:
            parse_iso_date(date)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid date {date!r}; expected YYYY-MM-DD"
            ) from exc
    updated = await poll_once(app.state.http_client, historical_date=date)
    return {
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "updated_count": len(updated),
        "indices": updated,
    }


@app.get("/fetch-log")
def get_fetch_log(
    limit: int = Query(default=20, ge=1, le=500),
    date: str | None = Query(
        default=None, description="Filter by historical_date (YYYY-MM-DD)."
    ),
    path: str | None = Query(default=None, description="Optional log file path."),
) -> dict[str, Any]:
    log_path = path or settings.fetch_log_path
    records = load_records(log_path, historical_date=date, limit=limit)
    return {
        "log_path": log_path,
        "count": len(records),
        "records": records,
    }


@app.post("/replay")
async def trigger_replay(
    path: str | None = Query(default=None, description="JSONL log file to replay."),
    date: str | None = Query(
        default=None, description="Optional historical_date filter (YYYY-MM-DD)."
    ),
    delay_seconds: float = Query(default=0.5, ge=0.0, le=60.0),
    limit: int | None = Query(default=None, ge=1, le=500),
) -> dict[str, Any]:
    log_path = path or settings.replay_log_path or settings.fetch_log_path
    return await replay_records(
        log_path=log_path,
        historical_date=date,
        delay_seconds=delay_seconds,
        limit=limit,
    )
