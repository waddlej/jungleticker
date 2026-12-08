# Jungle Ticker

## TODO

- [x] Find source for market news to connect to sentiment model (`news-ingester`).
- Sounds
  - [x] Download background loop sounds (`services/sound-player/assets/sounds/loops/`)
  - [x] Download one-shot trigger sounds (`services/sound-player/assets/sounds/triggers/positive/` & `negative/`)
  - [x] Create file store to serve sounds (`sound-player` `/sounds`)
  - [x] Find endpoint library to play sounds (`sound-player`: FastAPI + Plotly Dash + Web Audio API)
- Triggers
  - [x] Define triggers for short term sounds like individual stock or sector changes (`stock-anomalies` microservice)
  - [x] Define sentiment range for looping background (`sound-player`)
- [x] Access Controls (Google OAuth2 in `sound-player`)
- Statistics
  - [x] Define statistics to collect (sentiment history, trigger log, stock anomalies, service health latency)
  - [x] Create endpoint to display statistics (`sound-player` `/`, `/state` and `health-monitor` `/`, `/status`, `/logs`)

## Design

Using [FinBERT Sentiment Regression](https://huggingface.co/peyterho/finbert-sentiment-regression) together with live/historical market index movements to generate an aggregate market signal (`-1.0` to `+1.0`) that selects a looping background jungle soundscape.

### Architecture

```mermaid
flowchart LR
    User(["Browser Client"])
    RSS(["RSS Feeds"])
    Yahoo(["Yahoo Finance API"])
    Google(["Google OAuth2"])

    PG[("postgres :5432")]
    TS["time-service :8005"]
    NI["news-ingester :8001"]
    MSent["market-sentiment :8000"]
    MI["market-indices :8002"]
    MSig["market-signal :8003"]
    SA["stock-anomalies :8007"]
    SP["sound-player :8004"]
    HM["health-monitor :8006"]

    RSS -->|"HTTPS GET RSS/XML"| NI
    Yahoo -->|"HTTPS GET Chart JSON"| MI
    Yahoo -->|"HTTPS GET Chart JSON"| SA

    NI <-->|"PostgreSQL SQL"| PG
    MI <-->|"PostgreSQL SQL"| PG
    SA <-->|"PostgreSQL SQL"| PG

    NI -->|"HTTP GET /time"| TS
    MI -->|"HTTP GET /time"| TS
    MSig -->|"HTTP GET /time"| TS
    SA -->|"HTTP GET /time"| TS

    NI -->|"HTTP POST /predict-sentiment"| MSent
    MSig -->|"HTTP GET /last-sentiment"| MSent
    MSig -->|"HTTP GET /indices"| MI
    SA -->|"HTTP GET /indices"| MI
    SP -->|"HTTP GET /signal"| MSig
    SA -->|"HTTP POST /triggers"| SP

    SP <-->|"HTTPS OAuth2/OIDC"| Google
    User <-->|"HTTP/HTTPS Dash + Audio + SSE /events"| SP
    User <-->|"HTTP/HTTPS Dash UI"| HM

    HM -->|"HTTP GET /healthz"| TS
    HM -->|"HTTP GET /healthz"| NI
    HM -->|"HTTP GET /healthz"| MSent
    HM -->|"HTTP GET /healthz"| MI
    HM -->|"HTTP GET /healthz"| MSig
    HM -->|"HTTP GET /healthz"| SA
    HM -->|"HTTP GET /healthz"| SP
```

### Services

| Service                | Directory                    |  Port  |         Compute         | Purpose                                                                                                                                                                                                                                                                                                        |
| :--------------------- | :--------------------------- | :----: | :---------------------: | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **`postgres`**         | _(pre-built image)_          | `5432` |           CPU           | PostgreSQL 18 archive storing live and historical intraday `5m` index bars and headlines so each day is downloaded once and replayed offline (Cloud SQL default version on GKE).                                                                                                                               |
| **`market-sentiment`** | `services/market-sentiment/` | `8000` | GPU (local) / CPU (GKE) | Runs FinBERT sentiment regression (`POST /predict-sentiment`, `GET /last-sentiment`, `GET /healthz`).                                                                                                                                                                                                          |
| **`news-ingester`**    | `services/news-ingester/`    | `8001` |           CPU           | Polls financial RSS feeds (Yahoo Finance, CNBC, MarketWatch, or dated Google News RSS), logs fetches, and forwards headlines to `market-sentiment` (`POST /poll`, `GET /fetch-log`, `POST /replay`, `GET /healthz`).                                                                                           |
| **`market-indices`**   | `services/market-indices/`   | `8002` |           CPU           | Collects market indices (`^GSPC`, `^DJI`, `^IXIC`, `^RUT`, `^VIX`) and percentage changes, logs fetches, and supports historical/replay modes (`GET /indices`, `GET /indices/{symbol}`, `POST /poll`, `GET /fetch-log`, `POST /replay`, `GET /healthz`).                                                       |
| **`market-signal`**    | `services/market-signal/`    | `8003` |           CPU           | Combines `market-sentiment` and `market-indices` with EMA smoothing and time-scaled staleness weight decay into a single normalized market signal (`GET /signal`, `POST /poll`, `GET /healthz`).                                                                                                               |
| **`sound-player`**     | `services/sound-player/`     | `8004` |           CPU           | FastAPI + Plotly Dash dashboard and Web Audio API mixer that maps `market-signal` with hysteresis to background jungle soundscape profiles, blends loops, plots sentiment history, and logs/plays triggered events (`GET /`, `GET /profiles`, `POST /triggers`, `GET /events`, `GET /sounds`, `GET /healthz`). |
| **`time-service`**     | `services/time-service/`     | `8005` |           CPU           | Shared simulation clock and live/replay mode control plane that synchronizes `market-indices`, `news-ingester`, and `market-signal` (`GET /time`, `GET/POST /mode`, `POST /pause`, `POST /resume`, `GET /healthz`).                                                                                            |
| **`health-monitor`**   | `services/health-monitor/`   | `8006` |           CPU           | FastAPI + Plotly Dash dashboard that polls and logs `/healthz` outputs and response latency across all other services (`GET /`, `GET /status`, `GET /logs`, `POST /poll`, `GET /healthz`).                                                                                                                     |
| **`stock-anomalies`**  | `services/stock-anomalies/`  | `8007` |           CPU           | Monitors S&P 500 leaders & sector ETFs for intraday anomalies (flash moves, rolling Z-score, volume spikes, S&P 500 divergence, daily thresholds) and sends positive/negative triggers to `sound-player` (`GET /anomalies`, `GET /watchlist`, `POST /poll`, `GET /healthz`).                                   |

### Service APIs

#### `market-sentiment` (`:8000`)

- `GET /healthz`: Returns service health, device (`cuda`/`cpu`), and model name.
- `GET /last-sentiment`: Returns the rolling average `sentiment_score` (last 10 headlines) along with the latest scored headline and timestamp.
- `GET /recent-sentiments`: Lists up to `limit` (default `10`) recently scored headlines and their average score.
- `POST /predict-sentiment`: Runs FinBERT sentiment regression on `{"text": "..."}` and appends the result to the rolling history.

#### `news-ingester` (`:8001`)

- `GET /healthz`: Returns service health, active mode, sent headline count, and last poll time.
- `GET /mode`: Returns the current mode (`live` / `replay`), `historical_date`, and `replay_interval_seconds`.
- `POST /mode`: Switches `news-ingester` between `live` and `replay` modes locally.
- `POST /poll`: Manually triggers an RSS feed poll (or historical Google News RSS fetch when `?date=YYYY-MM-DD` is provided).
- `GET /archive/dates`: Lists historical news dates archived in PostgreSQL.
- `GET /fetch-log`: Returns recent RSS fetch log entries from PostgreSQL.
- `POST /replay`: Replays archived headlines for a given `?date=YYYY-MM-DD` to `market-sentiment`.

#### `market-indices` (`:8002`)

- `GET /healthz`: Returns service health, active mode, tracked symbols, and last poll time.
- `GET /mode`: Returns the current mode, `historical_date`, `replay_interval_seconds`, `simulated_time`, and `replay_cycle`.
- `POST /mode`: Switches `market-indices` between `live` and `replay` modes locally.
- `GET /indices`: Returns the latest quotes (`^GSPC`, `^DJI`, `^IXIC`, `^RUT`, `^VIX`), `time_scale`, and replay metadata.
- `GET /indices/{symbol}`: Returns the latest quote for a single index symbol (e.g. `^GSPC`).
- `POST /poll`: Manually polls live quotes or downloads/caches historical `5m` bars for `?date=YYYY-MM-DD`.
- `GET /archive/dates`: Lists historical index dates and bar counts archived in PostgreSQL.
- `GET /fetch-log`: Returns recent index fetch log entries from PostgreSQL.
- `POST /replay`: Replays archived index ticks for a given `?date=YYYY-MM-DD`.

#### `market-signal` (`:8003`)

- `GET /healthz`: Returns service health, latest `smoothed_signal`, `data_mode`, and `data_date`.
- `GET /signal`: Returns `raw_signal`, `smoothed_signal`, per-component breakdown (`sentiment`, `equities`, `vix` with staleness decay factors), `simulated_time`, `replay_cycle`, and `time_scale`.
- `POST /poll`: Immediately polls `market-sentiment`, `market-indices`, and `time-service` and recomputes the signal.

#### `sound-player` (`:8004`)

- `GET /`: Serves the Plotly Dash dashboard and Web Audio API mixer UI.
- `GET /healthz`: Returns service health, OAuth status, signal/trigger counts, SSE subscriber count, and discovered audio catalog.
- `GET /state`: Returns the full current snapshot (`current_signal`, `blend_weights`, `signal_history`, `trigger_history`, and `sounds`).
- `GET /sounds`: Lists available background loops, trigger files, and `positive`/`negative` trigger pools scanned at startup.
- `GET /profiles`: Lists the 5 soundscape profiles (`sunny_canopy` through `monsoon_storm`) and their signal thresholds.
- `GET /sounds/{category}/{filename}` & `GET /sounds/triggers/{polarity}/{filename}`: Streams loop or trigger audio files.
- `POST /triggers`: Accepts a trigger event (`polarity` `"positive"`/`"negative"` or explicit `sound_id`, `symbol`, `reason`, `volume`), enforces per-category/symbol cooldowns, logs it, and broadcasts audio over SSE.
- `GET /events`: Server-Sent Events (SSE) stream pushing `snapshot`, `signal`, and `trigger` updates to connected browsers.
- `GET /auth/login`, `GET /auth/callback`, `GET /auth/logout`, `GET /auth/me`: Google OAuth2 (OIDC + PKCE via `Authlib`) login, callback, sign-out, and session inspection endpoints.

##### Background Soundscape Profiles (selected by `sound-player` from `smoothed_signal` with hysteresis):

| Smoothed Signal    | Profile ID        | Mood                                                 |
| :----------------- | :---------------- | :--------------------------------------------------- |
| `0.50` to `1.00`   | `sunny_canopy`    | Strong bullish — lively morning jungle chorus        |
| `0.15` to `0.50`   | `calm_forest`     | Mild bullish — peaceful rainforest and soft birdsong |
| `-0.15` to `0.15`  | `ambient_jungle`  | Neutral — steady crickets and rustling leaves        |
| `-0.50` to `-0.15` | `gathering_storm` | Mild bearish — rising wind and distant thunder       |
| `-1.00` to `-0.50` | `monsoon_storm`   | Strong bearish — heavy downpour and rolling thunder  |

#### `time-service` (`:8005`)

- `GET /healthz`: Returns service health and current simulation clock snapshot.
- `GET /time`: Returns `mode`, `historical_date`, `simulated_time`, `day_start`/`day_end` (`09:30`–`16:05` `America/New_York` in UTC), `time_scale`, `replay_cycle`, and `paused` state.
- `GET /mode`: Alias of `GET /time` returning the current clock mode and settings.
- `POST /mode`: Sets `live` or `replay` mode (`historical_date`, `replay_interval_seconds`, `step_seconds`, `paused`, `replay_loop`) for all synced services.
- `POST /pause`: Pauses the replay clock (`time_scale` becomes `0.0`).
- `POST /resume`: Resumes the replay clock from its paused simulated time.

#### `health-monitor` (`:8006`)

- `GET /` (or `/health/` on GKE): Serves the Plotly Dash service health dashboard, latency chart, and filterable `/healthz` output log.
- `GET /healthz`: Returns health-monitor status and healthy/total monitored service counts.
- `GET /status`: Returns the latest `/healthz` check result and latency for each monitored service.
- `GET /logs`: Returns historical `/healthz` poll logs (filterable by `?service=` and `?limit=`).
- `POST /poll`: Immediately polls `/healthz` on all monitored services.

#### `stock-anomalies` (`:8007`)

- `GET /healthz`: Returns service health, active mode/date, watchlist size, anomalies recorded, and triggers sent.
- `GET /anomalies`: Returns recent detected intraday anomalies (`flash_move`, `zscore`, `volume_spike`, `sp500_divergence`, `daily_threshold`).
- `GET /watchlist`: Returns the monitored S&P 500 leaders & sector ETFs along with their latest `5m` bar data.
- `POST /poll`: Manually runs a live watchlist poll and evaluates all anomaly detectors.

## Dependencies

This project uses Python 3.12. [Astral uv](https://github.com/astral-sh/uv) manages Python dependencies for each microservice.

## Deployment

Using `kustomization.yaml` and `patch.yaml` to keep the local Minikube setup separate from future Google Cloud (GKE) deployment. See [Kustomize](https://kubernetes.io/docs/tasks/manage-kubernetes-objects/kustomization/).

### Local Minikube (fish shell)

Run from the `jungleticker/` root directory:

```fish
# 1. Start Minikube with GPU support (if not already running)
minikube start --driver=docker --container-runtime=docker --gpus=all

# 2. Point fish at Minikube's Docker daemon and build all service images
minikube docker-env --shell fish | source
docker compose build

# 3. Deploy all services via Kustomize
kubectl apply -k k8s/overlays/minikube

# 4. Watch startup (first boot downloads the FinBERT model)
kubectl rollout status deployment/time-service
kubectl rollout status deployment/market-sentiment
kubectl rollout status deployment/news-ingester
kubectl rollout status deployment/market-indices
kubectl rollout status deployment/market-signal
kubectl rollout status deployment/sound-player
kubectl rollout status deployment/health-monitor
kubectl rollout status deployment/stock-anomalies
```

#### Rebuilding and restarting services (Minikube)

**Entire batch (all 8 services):**

```fish
minikube docker-env --shell fish | source
docker compose build
kubectl rollout restart deployment/time-service deployment/market-sentiment deployment/news-ingester deployment/market-indices deployment/market-signal deployment/sound-player deployment/health-monitor deployment/stock-anomalies
for svc in time-service market-sentiment news-ingester market-indices market-signal sound-player health-monitor stock-anomalies
    kubectl rollout status deployment/$svc
end
```

**Individual services (rebuild + restart, or restart only by omitting `docker compose build`):**

```fish
minikube docker-env --shell fish | source

# market-sentiment (GPU — uses Recreate strategy so old pod stops before new pod starts)
docker compose build market-sentiment
kubectl rollout restart deployment/market-sentiment
kubectl rollout status deployment/market-sentiment

# news-ingester
docker compose build news-ingester
kubectl rollout restart deployment/news-ingester
kubectl rollout status deployment/news-ingester

# market-indices
docker compose build market-indices
kubectl rollout restart deployment/market-indices
kubectl rollout status deployment/market-indices

# market-signal
docker compose build market-signal
kubectl rollout restart deployment/market-signal
kubectl rollout status deployment/market-signal

# sound-player
docker compose build sound-player
kubectl rollout restart deployment/sound-player
kubectl rollout status deployment/sound-player

# time-service
docker compose build time-service
kubectl rollout restart deployment/time-service
kubectl rollout status deployment/time-service

# health-monitor
docker compose build health-monitor
kubectl rollout restart deployment/health-monitor
kubectl rollout status deployment/health-monitor
```

### Docker Compose (without Minikube)

To build and run all services directly on your host Docker daemon (with PostgreSQL data persisted in the `postgres-data` volume):

```fish
docker compose up --build
```

### Google Cloud (GKE)

1. Set up your local GKE environment variables (gitignored):

   ```fish
   cp scripts/gke_env.fish.example scripts/gke_env.fish
   # Edit scripts/gke_env.fish with your PROJECT_ID and ORG_ID, then:
   source scripts/gke_env.fish
   gcloud config set project $PROJECT_ID
   ```

2. Build and push all images to Google Artifact Registry (`market-sentiment` uses `Dockerfile.cpu` so it runs on standard CPU nodes without GPU quota):

   ```fish
   minikube docker-env --unset --shell fish | source
   docker build -f services/market-sentiment/Dockerfile.cpu -t $AR_REPO/market-sentiment:latest services/market-sentiment
   docker push $AR_REPO/market-sentiment:latest

   docker compose build time-service news-ingester market-indices market-signal sound-player health-monitor
   for svc in time-service news-ingester market-indices market-signal sound-player health-monitor
       docker tag $svc:local $AR_REPO/$svc:latest
       docker push $AR_REPO/$svc:latest
   end
   ```

3. Update `REGION` and `PROJECT_ID` in `k8s/overlays/gke/kustomization.yaml` (e.g. `sed -i "s/REGION/$REGION/g; s/PROJECT_ID/$PROJECT_ID/g" k8s/overlays/gke/kustomization.yaml`) and set `JUNGLETICKER_DOMAIN` in `scripts/gke_env.fish`, then deploy (`/` → `sound-player` and `/health/` → `health-monitor`, while all other services remain internal `ClusterIP`):

   ```fish
   gcloud container clusters get-credentials $GKE_CLUSTER --zone=$ZONE
   kubectl kustomize k8s/overlays/gke | sed "s/DOMAIN/$JUNGLETICKER_DOMAIN/g" | kubectl apply -f -
   for svc in postgres time-service market-sentiment news-ingester market-indices market-signal sound-player health-monitor
       kubectl rollout status deployment/$svc
   end

   # Get the GKE Ingress external IP (takes ~1-3 min) and point your domain's A record to it
   kubectl get ingress jungleticker-ingress -w

   # Watch Google ManagedCertificate provisioning (becomes Active ~10-15 min after DNS propagates)
   kubectl describe managedcertificate jungleticker-cert
   ```

   _(If Google OAuth2 is enabled, set `OAUTH_REDIRECT_URI=https://$JUNGLETICKER_DOMAIN/auth/callback` on `sound-player` and add that URI in Google Cloud Console.)_

4. Pause, restore, or tear down the GKE cluster to control costs:

   ```fish
   ./scripts/gke-cluster.fish pause     # Scale nodes to 0 (keeps cluster & Postgres PVC)
   ./scripts/gke-cluster.fish resume    # Restore nodes & wait for all services
   ./scripts/gke-cluster.fish delete    # Delete cluster completely ($0 compute & LB)
   ./scripts/gke-cluster.fish create    # Recreate cluster & apply k8s/overlays/gke
   ```

## Usage

### Port-forwarding (Minikube only)

If running in Minikube, use the helper script (automatically stops and recreates any existing forwards on those ports):

```fish
# Forward all 8 HTTP services (8000-8007)
./scripts/port-forward.fish

# Include PostgreSQL (5432), forward a single service, or stop all
./scripts/port-forward.fish --all
./scripts/port-forward.fish sound-player
./scripts/port-forward.fish --stop
```

### Checking Live Outputs

```fish
# Simulation clock & mode status
curl http://localhost:8005/time

# Aggregate market signal & background jungle soundscape profiles
curl http://localhost:8003/signal
curl http://localhost:8004/profiles

# Latest market indices & percentage changes
curl http://localhost:8002/indices
curl http://localhost:8002/indices/%5EGSPC

# Last scored headline & direct sentiment inference
curl http://localhost:8000/last-sentiment
curl -X POST http://localhost:8000/predict-sentiment \
  -H "Content-Type: application/json" \
  -d '{"text": "Revenue beat expectations by 12%."}'

# Manually trigger an RSS poll
curl -X POST http://localhost:8001/poll

# Open the Plotly Dash + Web Audio dashboard and Health Monitor dashboard
http://localhost:8004
http://localhost:8006

# Health Monitor JSON status & /healthz logs
curl http://localhost:8006/status
curl http://localhost:8006/logs

# Send a test trigger sound event to sound-player (random from positive/ or negative/ pool, or explicit sound_id)
curl -X POST http://localhost:8004/triggers \
  -H "Content-Type: application/json" \
  -d '{"polarity": "negative", "symbol": "NVDA", "reason": "NVDA dropped 4.5% in 5m", "volume": 0.9}'

# Inspect detected S&P 500 stock anomalies
curl http://localhost:8007/anomalies
```

Watch live logs in Minikube:

```fish
kubectl logs -f deployment/time-service
kubectl logs -f deployment/market-sentiment
kubectl logs -f deployment/news-ingester
kubectl logs -f deployment/market-indices
kubectl logs -f deployment/market-signal
```

### Access Controls (Google OAuth2 on `sound-player`)

OAuth2 is optional and stays **disabled** when `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` are empty (so local Minikube/Compose works immediately). To enable Google OAuth2:

1. Create an **OAuth 2.0 Client ID** (Web application) in Google Cloud Console (`APIs & Services -> Credentials`), download its `client_secret_*.json`, and add your authorized redirect URI:
   - Local: `http://localhost:8004/auth/callback`
   - GKE: `https://$JUNGLETICKER_DOMAIN/auth/callback`
2. Enable (or disable) OAuth2 using the helper scripts:

```fish
# Minikube
./scripts/enable-oauth-minikube.fish path/to/client_secret.json "you@gmail.com"
./scripts/enable-oauth-minikube.fish --disable

# GKE (uses $GKE_CLUSTER, $ZONE, and $JUNGLETICKER_DOMAIN from scripts/gke_env.fish)
./scripts/enable-oauth-gke.fish path/to/client_secret.json "you@gmail.com"
./scripts/enable-oauth-gke.fish --disable
```

When enabled, `/`, `/state`, `/events`, `/profiles`, and `/sounds/*` require a verified Google login (`/healthz` stays public; `POST /triggers` accepts internal requests or `X-API-Key` if `TRIGGER_API_KEY` is set).

### Switching Modes (Live vs. Replay)

Use `scripts/set-mode.fish` to control `time-service` at runtime — `market-indices`, `news-ingester`, and `market-signal` automatically sync to its mode, `simulated_time`, `replay_cycle`, and `time_scale` (no pod restarts, port-forwards stay up):

```fish
# Replay a past trading day in sync (optional interval in seconds per 5m bar, default 15 = 20x)
# Automatically downloads & caches the day in PostgreSQL on first use, looping at day end
./scripts/set-mode.fish replay 2026-11-23 15   # Sunny Canopy rally day
./scripts/set-mode.fish replay 2026-11-20 15   # Monsoon Storm selloff day

# Pause or resume the replay clock
./scripts/set-mode.fish pause
./scripts/set-mode.fish resume

# Switch back to live data feeds
./scripts/set-mode.fish live

# Check the active clock & mode status
./scripts/set-mode.fish status

# On GKE (automatically opens & closes a temporary port-forward to time-service):
./scripts/gke-set-mode.fish replay 2026-11-23 15
./scripts/gke-set-mode.fish pause
./scripts/gke-set-mode.fish resume
./scripts/gke-set-mode.fish live
./scripts/gke-set-mode.fish status
```

### PostgreSQL Archive & Manual Replay API

**PostgreSQL (`postgres:5432`)** stores both live fetches and downloaded past days (`historical_index_bars` with `5m` intraday bars for dates within the last ~58 days, and `historical_news_items`). Cached dates are never re-downloaded unless you pass `?refresh=true`. On Google Cloud (GKE), point `DATABASE_URL` to **Cloud SQL for PostgreSQL**.

```fish
# Pre-download & archive a specific date (optional — replay also auto-downloads on miss)
curl -X POST "http://localhost:8002/poll?date=2026-11-20"
curl -X POST "http://localhost:8001/poll?date=2026-11-20"

# List all archived dates stored in PostgreSQL
curl http://localhost:8002/archive/dates
curl http://localhost:8001/archive/dates

# Trigger a one-shot replay directly via API
curl -X POST "http://localhost:8002/replay?date=2026-11-20&delay_seconds=5"
curl -X POST "http://localhost:8001/replay?date=2026-11-20&item_delay_seconds=5"
```
