import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from a2wsgi import WSGIMiddleware
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from sound_player.config import settings
from sound_player.dashboard import create_dash_app
from sound_player.hub import EventHub

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("sound_player")

hub = EventHub(
    max_signal_history=settings.max_signal_history,
    max_trigger_history=settings.max_trigger_history,
    default_cooldown_seconds=settings.default_trigger_cooldown_seconds,
    sounds_dir=settings.sounds_dir,
)


class TriggerPayload(BaseModel):
    sound_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=500)
    symbol: str | None = Field(default=None, max_length=32)
    volume: float = Field(default=0.9, ge=0.0, le=1.0)
    cooldown_seconds: float | None = Field(default=None, ge=0.0, le=3600.0)
    timestamp: str | None = None


async def poll_signal_once(client: httpx.AsyncClient) -> dict[str, Any] | None:
    try:
        response = await client.get(settings.signal_url)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Failed to fetch signal from %s: %s", settings.signal_url, exc)
        return None

    point = hub.record_signal(payload)
    hub.broadcast("signal", point)
    return point


async def _poll_loop(client: httpx.AsyncClient, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await poll_signal_once(client)
        except Exception:
            logger.exception("Unexpected error during signal poll cycle")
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


app = FastAPI(title="JungleTicker Sound Player", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    snap = hub.snapshot()
    return {
        "status": "ok",
        "signal_url": settings.signal_url,
        "signal_points": len(snap["signal_history"]),
        "trigger_events": len(snap["trigger_history"]),
        "sse_subscribers": hub.subscriber_count(),
        "sounds": snap["sounds"],
    }


@app.get("/state")
def get_state() -> dict[str, Any]:
    return hub.snapshot()


@app.get("/sounds")
def list_sounds() -> dict[str, dict[str, str]]:
    return hub.list_sounds()


@app.get("/sounds/{category}/{filename}")
def get_sound_file(category: str, filename: str) -> FileResponse:
    if category not in {"loops", "triggers"}:
        raise HTTPException(status_code=404, detail="Invalid sound category")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    base_dir = (Path(settings.sounds_dir) / category).resolve()
    target = (base_dir / filename).resolve()
    if not str(target).startswith(str(base_dir)) or not target.is_file():
        raise HTTPException(status_code=404, detail="Sound file not found")

    return FileResponse(target)


@app.post("/triggers")
def post_trigger(payload: TriggerPayload) -> dict[str, Any]:
    accepted, result = hub.record_trigger(
        sound_id=payload.sound_id,
        reason=payload.reason,
        symbol=payload.symbol,
        volume=payload.volume,
        cooldown_seconds=payload.cooldown_seconds,
        timestamp=payload.timestamp,
    )
    if accepted:
        hub.broadcast("trigger", result)
        logger.info(
            "Trigger fired | sound=%s | symbol=%s | reason=%s",
            result["sound_id"],
            result["symbol"] or "-",
            result["reason"],
        )
    return {"accepted": accepted, "event": result}


def _format_sse(event_type: str, data: dict[str, Any]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


@app.get("/events")
async def stream_events() -> StreamingResponse:
    queue = hub.subscribe()

    async def event_generator():
        try:
            yield _format_sse("snapshot", hub.snapshot())
            while True:
                try:
                    event_type, data = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield _format_sse(event_type, data)
                except TimeoutError:
                    yield ": ping\n\n"
        finally:
            hub.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


dash_app = create_dash_app(hub)
app.mount("/", WSGIMiddleware(dash_app.server))
