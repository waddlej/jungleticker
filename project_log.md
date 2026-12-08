# Project Log

## 2026-12-02
- `docker pull nvidia/cuda:13.5.0-cudnn-runtime-ubuntu26.04`
- `minikube start --driver=docker --container-runtime=docker --gpus=all`
- `uv add transformers accelerate bitsandbytes fastapi uvicorn torch confluent-kafka requests`
- Fixed syntax/entrypoint bugs in `main.py`, `__init__.py`, and `Dockerfile`; added `.gitignore`.
- Added CUDA detection in `main.py` and Kustomize base + Minikube (`NodePort`) / GKE (`LoadBalancer`) overlays.
- Updated `Dockerfile` to separate `.venv` from `src/` with BuildKit `uv` cache mount.

## 2026-12-03
- Chose direct HTTP between services over Kafka to avoid broker overhead.
- Extracted `market-sentiment` (`:8000`, GPU) from root `main.py`; added `GET /last-sentiment` + score logging.
- Added `news-ingester` (`:8001`, CPU) for RSS polling (`Yahoo`, `CNBC`, `MarketWatch`) -> `market-sentiment`.
- Added `compose.yaml` to build/run all services together.
- Added `market-indices` (`:8002`, CPU) using `httpx` + Yahoo Finance chart API (over `yfinance` to avoid `pandas`/`numpy` bloat).
- Added `market-signal` (`:8003`, CPU) combining sentiment (`0.40`), equities (`0.45`), and inverted `^VIX` (`0.15`) with EMA (`0.30`) + hysteresis (`0.05`) to pick 1 of 5 jungle soundscapes.
- Standardized naming: hyphens (`-`) for services/K8s/dirs, underscores (`_`) for Python packages.
- Added historical day (`HISTORICAL_DATE`), JSONL fetch logging (`FETCH_LOG_PATH`), and offline replay (`REPLAY_LOG_PATH`) to `news-ingester` and `market-indices`.
- Standardized formatting/linting with `ruff`.

## 2026-12-05
- Added `sound-player` (`:8004`, CPU) using FastAPI + Plotly Dash + Web Audio API over SSE (over Streamlit to keep browser `AudioContext` uninterrupted).
- Added `POST /triggers` with per-sound cooldowns, live Plotly sentiment graph, and trigger log table.
- Switched volume control to `dcc.Slider` + `clientside_callback`; removed synthesized audio fallbacks.
- Updated `market-sentiment` `GET /last-sentiment` to average a 10-headline rolling window.
- Set `strategy: type: Recreate` on `market-sentiment` to avoid 1-GPU `RollingUpdate` deadlocks in Minikube.
- Updated `news-ingester` replay to step headlines individually (`item_delay_seconds`).

## 2026-12-06
- Trimmed Docker images (dropped `accelerate`, `bitsandbytes`, `triton`, headers, static libs, `__pycache__`) and halved K8s CPU/RAM requests (`900m`/`2688Mi` -> `450m`/`1856Mi`).
- Updated `README.md` TODOs; removed unused `src/jungleticker/`.
- Converted root `pyproject.toml` + `uv.lock` into a `uv` workspace (`services/*`) and synced `.venv`.
- Added PostgreSQL (`postgres:18-trixie` + PVC, matching Cloud SQL default) for persistent live/historical logging, download-once caching, and `5m` intraday bar replay (dropped Redpanda/`confluent-kafka`).
- Added auto-download on cache miss in `REPLAY_MODE=true` for `market-indices` and `news-ingester`.
- Added `scripts/port-forward.fish` to refresh Minikube port-forwards cleanly.
- Fixed `sound-player` graph line thickness (`mode="lines"`), ordered `PROFILE_BANDS` top-down (`sunny_canopy` -> `monsoon_storm`), and added active mode/date badge.
- Added runtime `POST /mode` switching (`live` and `replay` only; removed `historical` mode) with `scripts/set-mode.fish` and `scripts/gke-set-mode.fish`.
- Switched `market-sentiment` GPU `Dockerfile` to `pytorch/pytorch:2.15.0-cuda13.2-cudnn9-runtime` (`--system-site-packages` venv); added CPU-only `Dockerfile.cpu` and stripped GPU from `k8s/overlays/gke/` for GCP Free Trial.
- Added `scripts/gke_env.fish.example` (gitignored `scripts/gke_env.fish`) for GCP variables.
- Added `scripts/gke-cluster.fish` for GKE cluster pause/restore/delete/create.
- Added optional Google OAuth2 authentication (`GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`, `ALLOWED_EMAILS`, `TRIGGER_API_KEY`) to `sound-player` using `SessionMiddleware` + ASGI `AuthASGIMiddleware`.
- Fixed Dash 4 volume slider tooltip dark-theme styling (`.dash-slider-tooltip` + inline tooltip style).
- Moved soundscape profile selection, `HYSTERESIS`, and `GET /profiles` from `market-signal` into `sound-player` so `market-signal` owns only the numeric signal.
- Added exponential staleness weight decay (`WEIGHT_DECAY_HALF_LIFE_SECONDS=1800`) to `market-signal`, scaled by replay `time_scale` to match live decay behavior.
- Added `time-service` (`:8005`, CPU) as the shared simulation clock and single `POST /mode` control plane (`live`, `replay`, `pause`, `resume`), synchronizing `market-indices`, `news-ingester`, and `market-signal` to `simulated_time` and `replay_cycle`.
- Updated `sound-player` dashboard to show `simulated_time` and speed multiplier in the replay badge, plot replay history on `Simulated Time (UTC)`, and reset chart history on new replay cycles.
- Added `health-monitor` (`:8006`, CPU) using FastAPI + Plotly Dash (`a2wsgi`) to poll, chart latency (with downtime gap highlighting), and log `/healthz` outputs across all other services (`GET /`, `GET /status`, `GET /logs`, `POST /poll`, `GET /healthz`).
- Configured GKE native HTTPS (`Ingress` + `ManagedCertificate` + `BackendConfig` + `FrontendConfig`) via `$JUNGLETICKER_DOMAIN` in `scripts/gke_env.fish`, exposing only `sound-player` (`/`) and `health-monitor` (`/health/`).
- Updated `sound-player` to scan `assets/sounds/triggers/positive/` and `negative/` once at startup and randomly select a matching trigger sound when `POST /triggers` specifies `polarity`.
- Added `stock-anomalies` (`:8007`, CPU) monitoring S&P 500 leaders & sector ETFs (flash moves, rolling Z-score, volume spikes, S&P 500 divergence, daily thresholds) synced to `time-service` with PostgreSQL bar archiving and sending positive/negative triggers to `sound-player`.

## 2026-12-07
- Updated `time-service` to compute regular US market hours (`09:30`–`16:05`) in `America/New_York` (`tzdata` / `ZoneInfo`), eliminating winter EST pre-market replay delays.
- Fixed `stock-anomalies` mode/date/cycle state resets, opening-bar return calculation (avoiding overnight gap false triggers), `^GSPC` mode/date alignment, and catch-up tick handling.
- Updated `sound-player` to limit playback to 1 sound per trigger polarity at a time, keep the Trigger Event Log aligned with played audio, align trigger timestamps/markers onto the sentiment curve (clamping pre-start triggers), and migrate Google OAuth2 to `Authlib` (OIDC discovery + PKCE).
- Added `scripts/enable-oauth-gke.fish` for enabling/disabling Google OAuth2 on GKE using `scripts/gke_env.fish`.

## References
- Sentiment model: https://huggingface.co/peyterho/finbert-sentiment-regression
- Crossfade / Web Audio API: https://webaudioapi.com/
- Loop audio sources:
  - https://ocularsounds.com/products/rainforest
  - https://pixabay.com/sound-effects/nature-heavy-rain-233883
