import asyncio
import logging
from collections import deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query

from news_ingester.archive import (
    init_db,
    list_archived_dates,
    load_day_batch,
    load_day_items,
    save_items,
)
from news_ingester.config import settings
from news_ingester.fetcher import (
    NewsItem,
    build_historical_feed_url,
    fetch_feed,
    parse_iso_date,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("news_ingester")


class IngesterState:
    def __init__(self, max_seen: int) -> None:
        self.seen_ids: set[str] = set()
        self.seen_order: deque[str] = deque()
        self.max_seen = max_seen
        self.sent_count: int = 0
        self.replayed_batches: int = 0
        self.last_poll_at: str | None = None
        self.mode: str = (
            "replay"
            if settings.replay_mode
            else ("historical" if settings.historical_date else "live")
        )
        self.active_historical_date: str | None = settings.historical_date
        self.poll_lock = asyncio.Lock()

    def mark_seen(self, item_id: str) -> None:
        if item_id in self.seen_ids:
            return
        self.seen_ids.add(item_id)
        self.seen_order.append(item_id)
        if len(self.seen_order) > self.max_seen:
            evicted = self.seen_order.popleft()
            self.seen_ids.discard(evicted)


state = IngesterState(max_seen=settings.max_seen)


async def send_to_sentiment(client: httpx.AsyncClient, item: NewsItem) -> bool:
    try:
        response = await client.post(
            settings.sentiment_url,
            json={"text": item.title},
        )
        response.raise_for_status()
        return True
    except httpx.HTTPError as exc:
        logger.warning("Failed to send headline %r: %s", item.title[:60], exc)
        return False


async def poll_once(
    client: httpx.AsyncClient,
    historical_date: str | None = None,
    bypass_dedup: bool = False,
    refresh: bool = False,
) -> dict[str, Any]:
    effective_date = (
        historical_date if historical_date is not None else settings.historical_date
    )

    async with state.poll_lock:
        from_cache = False
        new_items: list[NewsItem] = []

        if effective_date:
            target_day = parse_iso_date(effective_date)
            if settings.database_url and not refresh:
                cached = await asyncio.to_thread(
                    load_day_items, settings.database_url, effective_date
                )
                if cached:
                    from_cache = True
                    new_items = [
                        item
                        for item in cached
                        if bypass_dedup or item.id not in state.seen_ids
                    ]
                    logger.info(
                        "Loaded %d cached headlines for %s from PostgreSQL (skipping RSS)",
                        len(cached),
                        effective_date,
                    )

            if not from_cache:
                feed_url = build_historical_feed_url(
                    settings.historical_news_query, target_day
                )
                fetched = await fetch_feed(
                    client, feed_url, settings.max_items_per_feed
                )
                if fetched and settings.database_url:
                    await asyncio.to_thread(
                        save_items, settings.database_url, effective_date, fetched
                    )
                new_items = [
                    item
                    for item in fetched
                    if bypass_dedup or item.id not in state.seen_ids
                ]
        else:
            feed_results = await asyncio.gather(
                *(
                    fetch_feed(client, url, settings.max_items_per_feed)
                    for url in settings.rss_feeds
                )
            )
            for items in feed_results:
                for item in items:
                    if bypass_dedup or item.id not in state.seen_ids:
                        new_items.append(item)

            if new_items and settings.fetch_log_enabled and settings.database_url:
                await asyncio.to_thread(
                    save_items,
                    settings.database_url,
                    datetime.now(UTC).date().isoformat(),
                    new_items,
                )

        now_iso = datetime.now(UTC).isoformat()
        state.mode = "historical" if effective_date else "live"
        state.active_historical_date = effective_date

        sent = 0
        for item in new_items:
            if await send_to_sentiment(client, item):
                state.mark_seen(item.id)
                state.sent_count += 1
                sent += 1
                logger.info("Sent | %s | %s", item.source, item.title)

        state.last_poll_at = now_iso
        return {"items_sent": sent, "from_cache": from_cache}


async def _send_recorded_batch(
    client: httpx.AsyncClient,
    record: dict[str, Any],
    item_delay_seconds: float = 0.0,
) -> int:
    sent = 0
    items = record.get("items") or []
    for idx, raw in enumerate(items):
        item = NewsItem(
            id=raw.get("id", ""),
            source=raw.get("source", "replay"),
            title=raw.get("title", ""),
            link=raw.get("link", ""),
            published=raw.get("published", ""),
        )
        if not item.title:
            continue
        if await send_to_sentiment(client, item):
            state.sent_count += 1
            sent += 1
            state.last_poll_at = datetime.now(UTC).isoformat()
            logger.info("Replay sent | %s | %s", item.source, item.title)
        if item_delay_seconds > 0 and idx < len(items) - 1:
            await asyncio.sleep(item_delay_seconds)
    state.last_poll_at = datetime.now(UTC).isoformat()
    state.mode = "replay"
    state.active_historical_date = record.get("historical_date")
    state.replayed_batches += 1
    return sent


async def replay_records(
    client: httpx.AsyncClient,
    historical_date: str | None = None,
    delay_seconds: float = 0.5,
    item_delay_seconds: float = 5.0,
    limit: int | None = None,
) -> dict[str, Any]:
    if not settings.database_url:
        return {"replayed_batches": 0, "items_sent": 0, "source": "none"}

    records = await asyncio.to_thread(
        load_day_batch,
        settings.database_url,
        historical_date,
        limit,
    )
    if not records:
        return {"replayed_batches": 0, "items_sent": 0, "source": "postgresql"}

    total_sent = 0
    for idx, record in enumerate(records):
        async with state.poll_lock:
            total_sent += await _send_recorded_batch(
                client, record, item_delay_seconds=item_delay_seconds
            )
        if delay_seconds > 0 and idx < len(records) - 1:
            await asyncio.sleep(delay_seconds)

    return {
        "replayed_batches": len(records),
        "items_sent": total_sent,
        "source": "postgresql",
    }


async def _poll_loop(client: httpx.AsyncClient, stop_event: asyncio.Event) -> None:
    if settings.replay_mode:
        auto_fetched = False
        while not stop_event.is_set():
            records = (
                await asyncio.to_thread(
                    load_day_batch,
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
                    target_day = parse_iso_date(settings.historical_date)
                    feed_url = build_historical_feed_url(
                        settings.historical_news_query, target_day
                    )
                    fetched = await fetch_feed(
                        client, feed_url, settings.max_items_per_feed
                    )
                    if fetched and settings.database_url:
                        await asyncio.to_thread(
                            save_items,
                            settings.database_url,
                            settings.historical_date,
                            fetched,
                        )
                        records = await asyncio.to_thread(
                            load_day_batch,
                            settings.database_url,
                            settings.historical_date,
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

            for record in records:
                if stop_event.is_set():
                    break
                async with state.poll_lock:
                    await _send_recorded_batch(
                        client,
                        record,
                        item_delay_seconds=settings.replay_interval_seconds,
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
            logger.exception("Unexpected error during RSS poll cycle")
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


app = FastAPI(title="JungleTicker News Ingester", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "sentiment_url": settings.sentiment_url,
        "feeds_configured": len(settings.rss_feeds),
        "database_configured": bool(settings.database_url),
        "replay_mode": settings.replay_mode,
        "replayed_batches": state.replayed_batches,
        "sent_count": state.sent_count,
        "last_poll_at": state.last_poll_at,
    }


@app.post("/poll")
async def trigger_poll(
    date: str | None = Query(
        default=None,
        description="Optional historical date (YYYY-MM-DD). Omit for live/default mode.",
    ),
    refresh: bool = Query(
        default=False,
        description="Force re-download from RSS even if date is in PostgreSQL.",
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
        bypass_dedup=bool(date),
        refresh=refresh,
    )
    return {
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "from_cache": result["from_cache"],
        "items_sent": result["items_sent"],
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
        load_day_batch,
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
    delay_seconds: float = Query(default=0.5, ge=0.0, le=60.0),
    item_delay_seconds: float = Query(
        default=5.0,
        ge=0.0,
        le=60.0,
        description="Seconds to pause between each headline within a batch.",
    ),
    limit: int | None = Query(default=None, ge=1, le=500),
) -> dict[str, Any]:
    return await replay_records(
        client=app.state.http_client,
        historical_date=date,
        delay_seconds=delay_seconds,
        item_delay_seconds=item_delay_seconds,
        limit=limit,
    )
