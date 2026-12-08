# health-monitor

FastAPI + Plotly Dash service health monitor, response latency plotter, and `/healthz` log viewer (`:8006`).

## Design

- **Framework**: Matches `sound-player` — FastAPI async polling + JSON APIs with Plotly Dash mounted via `a2wsgi` (`WSGIMiddleware`) and dark Slate/Emerald styling.
- **Reverse-Proxy Subpath Support**: Supports `BASE_PATH` (set to `/health` on GKE Ingress) while keeping root `/healthz` active for Kubernetes readiness/liveness and GCP Load Balancer health checks.
- **Thread-Safe Ring Buffer** (`store.py`): `HealthStore` stores the latest status per service and a bounded `deque(maxlen=MAX_LOG_ENTRIES)` guarded by `threading.Lock`.

## Algorithms

1. **Concurrent Healthz Polling** (`poll_all_once`):
   - Polls all configured targets in parallel with `asyncio.gather`, timing each request with `time.perf_counter()` to record `latency_ms`, HTTP `status_code`, parsed JSON `payload`, or `error`.
2. **Downtime Gap Highlighting** (`_build_latency_figure` in `dashboard.py`):
   - Plots `latency_ms` when `ok == True` and `None` (`connectgaps=False`) when `ok == False` so outages break the service's line cleanly.
   - Detects contiguous failure intervals to draw translucent red `fig.add_vrect(...)` bands and plots red `×` markers at `y=0` with hover error details.

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /` (or `GET {BASE_PATH}/`) | Serves the Plotly Dash dashboard (service cards, latency chart, and filterable `/healthz` log table). |
| `GET /healthz` | Returns `{"status": "ok", "monitored_services", "healthy_services", "log_entries"}`. |
| `GET {BASE_PATH}/status` | Returns `healthy_count`, `total_count`, and the latest `/healthz` snapshot per service. |
| `GET {BASE_PATH}/logs?service=&limit=100` | Returns historical `/healthz` check entries, optionally filtered by `service`. |
| `POST {BASE_PATH}/poll` | Immediately polls `/healthz` on all monitored services. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `dash`, `a2wsgi`, `httpx`.
- **Monitored targets**: `time-service`, `market-sentiment`, `news-ingester`, `market-indices`, `market-signal`, `sound-player`, `stock-anomalies`.
- **Environment variables**: `HEALTH_TARGETS` (`name=url,...`), `POLL_INTERVAL_SECONDS` (`10`), `HTTP_TIMEOUT_SECONDS` (`5.0`), `MAX_LOG_ENTRIES` (`300`), `BASE_PATH` (`""` locally, `"/health"` on GKE).
