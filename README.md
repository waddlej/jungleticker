# Jungle Ticker

## TODO

- [x] Find source for market news to connect to sentiment model (`news-ingester`).
- Sounds
  - [x] Download background loop sounds (`services/sound-player/assets/sounds/loops/`)
  - [ ] Download one-shot trigger sounds (`services/sound-player/assets/sounds/triggers/`)
  - [x] Create file store to serve sounds (`sound-player` `/sounds`)
  - [x] Find endpoint library to play sounds (`sound-player`: FastAPI + Plotly Dash + Web Audio API)
- Triggers
  - [ ] Define triggers for short term sounds like individual stock or sector changes (trigger microservice)
  - [x] Define sentiment range for looping background (`market-signal`)
- [ ] Access Controls
- Statistics
  - [ ] Define statistics to collect
  - [ ] Create endpoint to display statistics (sentiment history & trigger log are live in `sound-player`)

## Design

Using [FinBERT Sentiment Regression](https://huggingface.co/peyterho/finbert-sentiment-regression) together with live/historical market index movements to generate an aggregate market signal (`-1.0` to `+1.0`) that selects a looping background jungle soundscape.

### Services

| Service                | Directory                    |  Port  | Compute | Purpose                                                                                                                                                                                                                                                  |
| :--------------------- | :--------------------------- | :----: | :-----: | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **`postgres`**         | *(pre-built image)*          | `5432` |   CPU   | PostgreSQL 17 archive storing live and historical intraday `5m` index bars and headlines so each day is downloaded once and replayed offline (Cloud SQL on GKE).                                                                                         |
| **`market-sentiment`** | `services/market-sentiment/` | `8000` |   GPU   | Runs FinBERT sentiment regression (`POST /predict-sentiment`, `GET /last-sentiment`, `GET /healthz`).                                                                                                                                                    |
| **`news-ingester`**    | `services/news-ingester/`    | `8001` |   CPU   | Polls financial RSS feeds (Yahoo Finance, CNBC, MarketWatch, or dated Google News RSS), logs fetches, and forwards headlines to `market-sentiment` (`POST /poll`, `GET /fetch-log`, `POST /replay`, `GET /healthz`).                                     |
| **`market-indices`**   | `services/market-indices/`   | `8002` |   CPU   | Collects market indices (`^GSPC`, `^DJI`, `^IXIC`, `^RUT`, `^VIX`) and percentage changes, logs fetches, and supports historical/replay modes (`GET /indices`, `GET /indices/{symbol}`, `POST /poll`, `GET /fetch-log`, `POST /replay`, `GET /healthz`). |
| **`market-signal`**    | `services/market-signal/`    | `8003` |   CPU   | Combines `market-sentiment` and `market-indices` with EMA smoothing and hysteresis into a single market signal and background soundscape profile (`GET /signal`, `GET /profiles`, `POST /poll`, `GET /healthz`).                                         |
| **`sound-player`**     | `services/sound-player/`     | `8004` |   CPU   | FastAPI + Plotly Dash dashboard and Web Audio API mixer that blends background jungle loops from `market-signal`, plots sentiment history, and logs/plays triggered events (`GET /`, `POST /triggers`, `GET /events`, `GET /sounds`, `GET /healthz`).    |

### Background Soundscape Profiles

| Smoothed Signal    | Profile ID        | Mood                                                 |
| :----------------- | :---------------- | :--------------------------------------------------- |
| `0.50` to `1.00`   | `sunny_canopy`    | Strong bullish — lively morning jungle chorus        |
| `0.15` to `0.50`   | `calm_forest`     | Mild bullish — peaceful rainforest and soft birdsong |
| `-0.15` to `0.15`  | `ambient_jungle`  | Neutral — steady crickets and rustling leaves        |
| `-0.50` to `-0.15` | `gathering_storm` | Mild bearish — rising wind and distant thunder       |
| `-1.00` to `-0.50` | `monsoon_storm`   | Strong bearish — heavy downpour and rolling thunder  |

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
kubectl rollout status deployment/market-sentiment
kubectl rollout status deployment/news-ingester
kubectl rollout status deployment/market-indices
kubectl rollout status deployment/market-signal
kubectl rollout status deployment/sound-player
```

#### Rebuilding and restarting services (Minikube)

**Entire batch (all 5 services):**

```fish
minikube docker-env --shell fish | source
docker compose build
kubectl rollout restart deployment/market-sentiment deployment/news-ingester deployment/market-indices deployment/market-signal deployment/sound-player
for svc in market-sentiment news-ingester market-indices market-signal sound-player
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
```

### Docker Compose (without Minikube)

To build and run all services directly on your host Docker daemon (with PostgreSQL data persisted in the `postgres-data` volume):

```fish
docker compose up --build
```

### Google Cloud (GKE)

1. Build and push all images to Google Artifact Registry:

   ```fish
   docker compose build
   for svc in market-sentiment news-ingester market-indices market-signal sound-player
       docker tag $svc:local REGION-docker.pkg.dev/PROJECT_ID/jungleticker/$svc:latest
       docker push REGION-docker.pkg.dev/PROJECT_ID/jungleticker/$svc:latest
   end
   ```

2. Update `REGION` and `PROJECT_ID` in `k8s/overlays/gke/kustomization.yaml` (and the GPU accelerator in `k8s/overlays/gke/patch.yaml` if needed).

3. Deploy to your GKE cluster:

   ```fish
   kubectl apply -k k8s/overlays/gke
   kubectl rollout status deployment/postgres
   kubectl rollout status deployment/market-sentiment
   kubectl rollout status deployment/news-ingester
   kubectl rollout status deployment/market-indices
   kubectl rollout status deployment/market-signal
   kubectl rollout status deployment/sound-player
   ```

## Usage

### Port-forwarding (Minikube only)

If running in Minikube, use the helper script (automatically stops and recreates any existing forwards on those ports):

```fish
# Forward all 5 HTTP services (8000-8004)
./scripts/port-forward.fish

# Include PostgreSQL (5432), forward a single service, or stop all
./scripts/port-forward.fish --all
./scripts/port-forward.fish sound-player
./scripts/port-forward.fish --stop
```

### Checking Live Outputs

```fish
# Aggregate market signal & active background jungle soundscape
curl http://localhost:8003/signal
curl http://localhost:8003/profiles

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

# Open the Plotly Dash + Web Audio dashboard
http://localhost:8004

# Send a test trigger sound event to sound-player
curl -X POST http://localhost:8004/triggers \
  -H "Content-Type: application/json" \
  -d '{"sound_id": "thunderclap", "symbol": "NVDA", "reason": "NVDA dropped 4.5% in 5m", "volume": 0.9}'
```

Watch live logs in Minikube:

```fish
kubectl logs -f deployment/market-sentiment
kubectl logs -f deployment/news-ingester
kubectl logs -f deployment/market-indices
kubectl logs -f deployment/market-signal
```

### Historical Day Mode

Both external-data services (`news-ingester` and `market-indices`) support fetching data for a specific past date (`YYYY-MM-DD`):

- **On demand via API:**

  ```fish
  curl -X POST "http://localhost:8002/poll?date=2025-04-04"
  curl -X POST "http://localhost:8001/poll?date=2025-04-04"
  curl -X POST http://localhost:8003/poll
  curl http://localhost:8003/signal
  ```

- **At startup via Docker Compose (`fish`):**

  ```fish
  set -x HISTORICAL_DATE 2025-04-04
  docker compose up
  ```

### Fetch Logging, PostgreSQL Archive & Offline Replay

- **PostgreSQL (`postgres:5432`)** stores both live fetches and downloaded historical days (`historical_index_bars` with `5m` intraday bars for dates within the last ~58 days, and `historical_news_items`). Re-polling a cached date loads directly from PostgreSQL without hitting Yahoo Finance or Google News again (pass `?refresh=true` to force a re-download). On Google Cloud (GKE), point `DATABASE_URL` to **Cloud SQL for PostgreSQL**.

- **Download & archive a recent historical day (with `5m` intraday bars):**

  ```fish
  curl -X POST "http://localhost:8002/poll?date=2026-11-20"
  curl -X POST "http://localhost:8001/poll?date=2026-11-20"

  # List all archived dates stored in PostgreSQL
  curl http://localhost:8002/archive/dates
  curl http://localhost:8001/archive/dates
  ```

- **Replay archived intraday ticks & headlines step-by-step (no external internet calls):**

  ```fish
  curl -X POST "http://localhost:8002/replay?date=2026-11-20&delay_seconds=5"
  curl -X POST "http://localhost:8001/replay?date=2026-11-20&item_delay_seconds=5"
  ```

- **Switch modes at runtime without restarting pods (`fish`):**

  ```fish
  # Replay a historical day step-by-step (auto-downloads into PostgreSQL if not cached yet)
  ./scripts/set-mode.fish replay 2026-11-23 5

  # Switch straight back to live feeds (no pod restarts, port-forwards stay up)
  ./scripts/set-mode.fish live

  # Check current mode
  ./scripts/set-mode.fish status
  ```
