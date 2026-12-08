import asyncio
import hmac
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from a2wsgi import WSGIMiddleware
from fastapi import FastAPI, HTTPException
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from sound_player.auth import router as auth_router
from sound_player.config import settings
from sound_player.dashboard import create_dash_app
from sound_player.hub import EventHub
from sound_player.mixer import profiles_as_dicts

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
    hysteresis=settings.hysteresis,
)


class TriggerPayload(BaseModel):
    sound_id: str | None = Field(default=None, min_length=1, max_length=128)
    polarity: Literal["positive", "negative"] | None = None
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
        current = hub.snapshot().get("current_signal") or {}
        wait_seconds = (
            min(2.0, float(settings.poll_interval_seconds))
            if current.get("data_mode") == "replay"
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


app = FastAPI(title="JungleTicker Sound Player", lifespan=lifespan)
app.include_router(auth_router)


class AuthASGIMiddleware:
    """Protect UI/API routes with Google OAuth2 session while keeping /healthz and /triggers accessible."""

    def __init__(self, asgi_app: Any) -> None:
        self.asgi_app = asgi_app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.asgi_app(scope, receive, send)
            return

        path: str = scope.get("path", "/")
        method: str = scope.get("method", "GET")

        if path == "/healthz" or path.startswith("/auth/"):
            await self.asgi_app(scope, receive, send)
            return

        if path == "/triggers" and method == "POST":
            if settings.trigger_api_key:
                headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in scope.get("headers", [])
                }
                provided = headers.get("x-api-key", "")
                if not hmac.compare_digest(provided, settings.trigger_api_key):
                    resp = JSONResponse({"detail": "Invalid API key"}, status_code=401)
                    await resp(scope, receive, send)
                    return
            await self.asgi_app(scope, receive, send)
            return

        if settings.oauth_enabled:
            session = scope.get("session") or {}
            if not session.get("user"):
                is_api_or_dash = (
                    method != "GET"
                    or path in {"/state", "/events", "/sounds", "/profiles"}
                    or path.startswith(("/sounds/", "/_dash-"))
                )
                if is_api_or_dash:
                    resp = JSONResponse(
                        {"detail": "Authentication required"}, status_code=401
                    )
                else:
                    resp = RedirectResponse(url="/auth/login", status_code=302)
                await resp(scope, receive, send)
                return

        await self.asgi_app(scope, receive, send)


# AuthASGIMiddleware runs inside SessionMiddleware so scope["session"] is populated.
app.add_middleware(AuthASGIMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret_key,
    same_site="lax",
    https_only=bool(
        settings.oauth_redirect_uri
        and settings.oauth_redirect_uri.startswith("https://")
    ),
)


@app.get("/healthz")
def health() -> dict[str, Any]:
    snap = hub.snapshot()
    return {
        "status": "ok",
        "oauth_enabled": settings.oauth_enabled,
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
def list_sounds() -> dict[str, Any]:
    return hub.list_sounds()


@app.get("/profiles")
def get_profiles() -> dict[str, Any]:
    return {"profiles": profiles_as_dicts()}


@app.get("/sounds/triggers/{polarity}/{filename}")
def get_polarity_trigger_file(polarity: str, filename: str) -> FileResponse:
    if polarity not in {"positive", "negative"}:
        raise HTTPException(status_code=404, detail="Invalid trigger polarity")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    base_dir = (Path(settings.sounds_dir) / "triggers" / polarity).resolve()
    target = (base_dir / filename).resolve()
    if not str(target).startswith(str(base_dir)) or not target.is_file():
        raise HTTPException(status_code=404, detail="Sound file not found")

    return FileResponse(target)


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
    if not payload.sound_id and not payload.polarity:
        raise HTTPException(
            status_code=400,
            detail="Either sound_id or polarity ('positive' | 'negative') is required",
        )
    accepted, result = hub.record_trigger(
        sound_id=payload.sound_id,
        polarity=payload.polarity,
        reason=payload.reason,
        symbol=payload.symbol,
        volume=payload.volume,
        cooldown_seconds=payload.cooldown_seconds,
        timestamp=payload.timestamp,
    )
    if accepted:
        if result.get("play_audio", True):
            hub.broadcast("trigger", result)
        logger.info(
            "Trigger fired | sound=%s | polarity=%s | symbol=%s | play=%s | reason=%s",
            result["sound_id"],
            result["polarity"] or "-",
            result["symbol"] or "-",
            result.get("play_audio", True),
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
