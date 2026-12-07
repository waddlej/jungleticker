import asyncio
import logging
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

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


class ModePayload(BaseModel):
    mode: Literal["live", "replay"]
    historical_date: str | None = None
    replay_interval_seconds: float | None = Field(default=None, ge=0.1, le=300.0)


class IngesterState:
    def __init__(self, max_seen: int) -> None:
        self.seen_ids: set[str] = set()
        self.seen_order: deque[str] = deque()
        self.max_seen = max_seen
        self.sent_count: int = 0
        self.replayed_batches: int = 0
        self.last_poll_at: str | None = None
        self.mode: str = (
            "replay" if (settings.replay_mode or settings.historical_date) else "live"
        )
        self.active_historical_date: str | None = settings.historical_date
        self.replay_interval_seconds: float = settings.replay_interval_seconds
        self.mode_version: int = 0
        self.wake_event: asyncio.Event | None = None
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
    async with state.poll_lock:
        from_cache = False
        new_items: list[NewsItem] = []

        if historical_date:
            target_day = parse_iso_date(historical_date)
            if settings.database_url and not refresh:
                cached = await asyncio.to_thread(
                    load_day_items, settings.database_url, historical_date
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
                        historical_date,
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
                        save_items, settings.database_url, historical_date, fetched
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
    stop_event: asyncio.Event | None = None,
    wake_event: asyncio.Event | None = None,
    mode_version: int | None = None,
) -> int:
    sent = 0
    items = record.get("items") or []
    for idx, raw in enumerate(items):
        if stop_event and stop_event.is_set():
            break
        if mode_version is not None and state.mode_version != mode_version:
            break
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
            if stop_event and wake_event:
                if await _wait_interruptible(
                    stop_event, wake_event, item_delay_seconds
                ):
                    break
            else:
                await asyncio.sleep(item_delay_seconds)
    state.last_poll_at = datetime.now(UTC).isoformat()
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


def _parse_timestamp(raw: str | None) -> datetime | None:
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        try:
            dt = parsedate_to_datetime(cleaned)
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _schedule_replay_items(
    records: list[dict[str, Any]],
) -> list[tuple[datetime, NewsItem]]:
    epoch_start = datetime.min.replace(tzinfo=UTC)
    scheduled: list[tuple[datetime, NewsItem]] = []
    for record in records:
        for raw in record.get("items") or []:
            item = NewsItem(
                id=raw.get("id", ""),
                source=raw.get("source", "replay"),
                title=raw.get("title", ""),
                link=raw.get("link", ""),
                published=raw.get("published", ""),
            )
            if not item.title:
                continue
            item_ts = _parse_timestamp(item.published) or epoch_start
            scheduled.append((item_ts, item))
    scheduled.sort(key=lambda pair: pair[0])
    return scheduled


async def _fetch_clock(client: httpx.AsyncClient) -> dict[str, Any] | None:
    try:
        response = await client.get(settings.time_service_url)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug(
            "Unable to fetch clock from %s: %s", settings.time_service_url, exc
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
    scheduled: list[tuple[datetime, NewsItem]] = []
    current_cycle: int | None = None
    last_sim_time: datetime | None = None
    sent_indices: set[int] = set()
    last_live_poll_mono: float | None = None

    while not stop_event.is_set():
        wake_event.clear()
        version = state.mode_version
        if version != last_version:
            auto_fetched_dates.clear()
            cached_date = None
            scheduled = []
            current_cycle = None
            last_sim_time = None
            sent_indices.clear()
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
                scheduled = []
                current_cycle = None
                last_sim_time = None
                sent_indices.clear()
                last_live_poll_mono = None
            if clock_data.get("replay_interval_seconds") is not None:
                state.replay_interval_seconds = float(
                    clock_data["replay_interval_seconds"]
                )

        mode = state.mode
        target_date = state.active_historical_date

        if mode == "replay":
            if cached_date != target_date or not scheduled:
                records = (
                    await asyncio.to_thread(
                        load_day_batch,
                        settings.database_url,
                        target_date,
                    )
                    if settings.database_url
                    else []
                )
                if (
                    not records
                    and target_date
                    and target_date not in auto_fetched_dates
                ):
                    logger.info(
                        "Date %s not found in PostgreSQL; downloading once for replay...",
                        target_date,
                    )
                    try:
                        target_day = parse_iso_date(target_date)
                        feed_url = build_historical_feed_url(
                            settings.historical_news_query, target_day
                        )
                        fetched = await fetch_feed(
                            client, feed_url, settings.max_items_per_feed
                        )
                        if fetched:
                            if settings.database_url:
                                await asyncio.to_thread(
                                    save_items,
                                    settings.database_url,
                                    target_date,
                                    fetched,
                                )
                                records = await asyncio.to_thread(
                                    load_day_batch,
                                    settings.database_url,
                                    target_date,
                                )
                            if not records:
                                records = [
                                    {
                                        "recorded_at": datetime.now(UTC).isoformat(),
                                        "mode": "historical",
                                        "historical_date": target_date,
                                        "items": [asdict(item) for item in fetched],
                                    }
                                ]
                            auto_fetched_dates.add(target_date)
                    except Exception:
                        logger.exception(
                            "Failed to auto-download %s for replay", target_date
                        )

                if not records:
                    logger.warning(
                        "No replay records found in PostgreSQL for date=%s; waiting...",
                        target_date,
                    )
                    await _wait_interruptible(
                        stop_event, wake_event, min(5.0, state.replay_interval_seconds)
                    )
                    continue

                scheduled = _schedule_replay_items(records)
                cached_date = target_date
                current_cycle = None
                last_sim_time = None
                sent_indices.clear()

            sim_time = (
                _parse_timestamp(clock_data.get("simulated_time"))
                if clock_data and clock_data.get("mode") == "replay"
                else None
            )
            replay_cycle = (
                int(clock_data["replay_cycle"])
                if clock_data and clock_data.get("replay_cycle") is not None
                else None
            )
            poll_step = max(0.5, min(2.0, state.replay_interval_seconds))
            if sim_time is None:
                await _wait_interruptible(stop_event, wake_event, poll_step)
                continue

            is_new_cycle = (
                current_cycle is None
                or replay_cycle != current_cycle
                or (last_sim_time is not None and sim_time < last_sim_time)
            )
            if is_new_cycle:
                current_cycle = replay_cycle
                sent_indices.clear()
                state.replayed_batches += 1
                logger.info(
                    "Synced news replay cycle=%s date=%s (sim_time=%s, items=%d)",
                    current_cycle,
                    target_date,
                    sim_time.isoformat(),
                    len(scheduled),
                )
            last_sim_time = sim_time

            for idx, (item_ts, item) in enumerate(scheduled):
                if stop_event.is_set() or state.mode_version != version:
                    break
                if idx in sent_indices or item_ts > sim_time:
                    continue
                async with state.poll_lock:
                    if await send_to_sentiment(client, item):
                        state.sent_count += 1
                        state.last_poll_at = datetime.now(UTC).isoformat()
                        logger.info(
                            "Replay sent (cycle=%s sim_time=%s pub=%s) | %s",
                            current_cycle,
                            sim_time.isoformat(),
                            item.published or "n/a",
                            item.title,
                        )
                sent_indices.add(idx)

            await _wait_interruptible(stop_event, wake_event, poll_step)
            continue

        now_mono = asyncio.get_running_loop().time()
        if (
            last_live_poll_mono is None
            or (now_mono - last_live_poll_mono) >= settings.poll_interval_seconds
        ):
            try:
                await poll_once(client)
            except Exception:
                logger.exception("Unexpected error during RSS poll cycle")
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


app = FastAPI(title="JungleTicker News Ingester", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "replay_interval_seconds": state.replay_interval_seconds,
        "sentiment_url": settings.sentiment_url,
        "feeds_configured": len(settings.rss_feeds),
        "database_configured": bool(settings.database_url),
        "replayed_batches": state.replayed_batches,
        "sent_count": state.sent_count,
        "last_poll_at": state.last_poll_at,
    }


@app.get("/mode")
def get_mode() -> dict[str, Any]:
    return {
        "mode": state.mode,
        "historical_date": state.active_historical_date,
        "replay_interval_seconds": state.replay_interval_seconds,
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
        "historical_date": date or state.active_historical_date,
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
