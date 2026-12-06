import asyncio
import logging
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query

from news_ingester.config import settings
from news_ingester.fetch_log import append_record, load_records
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
            if settings.replay_log_path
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
) -> int:
    effective_date = (
        historical_date if historical_date is not None else settings.historical_date
    )
    if effective_date:
        target_day = parse_iso_date(effective_date)
        feed_urls = [
            build_historical_feed_url(settings.historical_news_query, target_day)
        ]
    else:
        feed_urls = settings.rss_feeds

    async with state.poll_lock:
        feed_results = await asyncio.gather(
            *(fetch_feed(client, url, settings.max_items_per_feed) for url in feed_urls)
        )

        new_items: list[NewsItem] = []
        for items in feed_results:
            for item in items:
                if bypass_dedup or item.id not in state.seen_ids:
                    new_items.append(item)

        now_iso = datetime.now(UTC).isoformat()
        state.mode = "historical" if effective_date else "live"
        state.active_historical_date = effective_date

        if new_items and settings.fetch_log_enabled:
            append_record(
                settings.fetch_log_path,
                {
                    "recorded_at": now_iso,
                    "mode": state.mode,
                    "historical_date": effective_date,
                    "items": [asdict(item) for item in new_items],
                },
            )

        sent = 0
        for item in new_items:
            if await send_to_sentiment(client, item):
                state.mark_seen(item.id)
                state.sent_count += 1
                sent += 1
                logger.info("Sent | %s | %s", item.source, item.title)

        state.last_poll_at = now_iso
        return sent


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
    log_path: str,
    historical_date: str | None = None,
    delay_seconds: float = 0.5,
    item_delay_seconds: float = 2.0,
    limit: int | None = None,
) -> dict[str, Any]:
    records = load_records(log_path, historical_date=historical_date, limit=limit)
    if not records:
        return {"replayed_batches": 0, "items_sent": 0, "log_path": log_path}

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
        "fetch_log_path": settings.fetch_log_path
        if settings.fetch_log_enabled
        else None,
        "replay_log_path": settings.replay_log_path,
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
) -> dict[str, Any]:
    if date:
        try:
            parse_iso_date(date)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid date {date!r}; expected YYYY-MM-DD"
            ) from exc
    sent = await poll_once(
        app.state.http_client,
        historical_date=date,
        bypass_dedup=bool(date),
    )
    return {
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "items_sent": sent,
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
    item_delay_seconds: float = Query(
        default=2.0,
        ge=0.0,
        le=60.0,
        description="Seconds to pause between each headline within a batch.",
    ),
    limit: int | None = Query(default=None, ge=1, le=500),
) -> dict[str, Any]:
    log_path = path or settings.replay_log_path or settings.fetch_log_path
    return await replay_records(
        client=app.state.http_client,
        log_path=log_path,
        historical_date=date,
        delay_seconds=delay_seconds,
        item_delay_seconds=item_delay_seconds,
        limit=limit,
    )
