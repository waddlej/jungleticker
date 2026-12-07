import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from a2wsgi import WSGIMiddleware
from fastapi import APIRouter, FastAPI, Query
from fastapi.responses import RedirectResponse

from health_monitor.config import settings
from health_monitor.dashboard import create_dash_app
from health_monitor.store import HealthStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("health_monitor")

target_names = [name for name, _ in settings.targets]
store = HealthStore(
    target_names=target_names,
    max_log_entries=settings.max_log_entries,
)


async def poll_target(client: httpx.AsyncClient, name: str, url: str) -> dict[str, Any]:
    start = time.perf_counter()
    timestamp = datetime.now(UTC).isoformat()
    try:
        response = await client.get(url)
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        try:
            payload: Any = response.json()
        except ValueError:
            payload = {"raw": response.text[:500]}
        ok = response.status_code == 200
        entry: dict[str, Any] = {
            "timestamp": timestamp,
            "service": name,
            "url": url,
            "ok": ok,
            "status_code": response.status_code,
            "latency_ms": latency_ms,
            "payload": payload,
            "error": None if ok else f"HTTP {response.status_code}",
        }
    except httpx.HTTPError as exc:
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        entry = {
            "timestamp": timestamp,
            "service": name,
            "url": url,
            "ok": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "payload": None,
            "error": str(exc),
        }

    store.record(entry)
    return entry


async def poll_all_once(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    results = await asyncio.gather(
        *(poll_target(client, name, url) for name, url in settings.targets)
    )
    ok_count = sum(1 for item in results if item["ok"])
    logger.info("Polled %d/%d services healthy", ok_count, len(results))
    return list(results)


async def _poll_loop(client: httpx.AsyncClient, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await poll_all_once(client)
        except Exception:
            logger.exception("Unexpected error during healthz poll cycle")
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


app = FastAPI(title="JungleTicker Health Monitor", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, Any]:
    snap = store.snapshot()
    return {
        "status": "ok",
        "monitored_services": snap["total_count"],
        "healthy_services": snap["healthy_count"],
        "log_entries": len(snap["logs"]),
    }


api_router = APIRouter(prefix=settings.base_path)


@api_router.get("/status")
def get_status() -> dict[str, Any]:
    snap = store.snapshot()
    return {
        "healthy_count": snap["healthy_count"],
        "total_count": snap["total_count"],
        "services": snap["latest"],
    }


@api_router.get("/logs")
def get_logs(
    service: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    snap = store.snapshot(service=service, limit=limit)
    return {
        "count": len(snap["logs"]),
        "logs": snap["logs"],
    }


@api_router.post("/poll")
async def trigger_poll() -> dict[str, Any]:
    results = await poll_all_once(app.state.http_client)
    return {"count": len(results), "results": results}


app.include_router(api_router)

if settings.base_path:

    @app.get(settings.base_path)
    def redirect_base_path() -> RedirectResponse:
        return RedirectResponse(url=f"{settings.base_path}/", status_code=307)


dash_app = create_dash_app(store, target_names, base_path=settings.base_path)
app.mount(settings.base_path or "/", WSGIMiddleware(dash_app.server))
