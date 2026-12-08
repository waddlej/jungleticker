# market-sentiment

FinBERT-based financial headline sentiment scoring microservice (`:8000`).

## Design

- **Role**: Stateless inference server with an in-memory bounded rolling history (`collections.deque`, `maxlen=SENTIMENT_WINDOW_SIZE`).
- **Compute**: Uses GPU (`CUDA`) when available (local Minikube via `Dockerfile`) and falls back automatically to CPU (GKE via `Dockerfile.cpu`).
- **Concurrency**: A `threading.Lock` (`_history_lock`) protects `recent_sentiments` across inference requests and read endpoints.

## Algorithms

1. **Sequence Regression Inference** (`POST /predict-sentiment`):
   - Tokenizes headline text (truncated/padded up to `max_length=512`) and runs `peyterho/finbert-sentiment-regression` under `torch.no_grad()`.
   - Extracts the scalar regression logit (`outputs.logits.squeeze().item()`) as a continuous sentiment score (roughly in `[-1.0, +1.0]`).
2. **Rolling Window Mean** (`GET /last-sentiment`):
   - Computes the arithmetic mean of the most recent `N` scored headlines (`N = SENTIMENT_WINDOW_SIZE`, default `10`) so a single outlier headline does not cause abrupt swings in the downstream market signal.

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /healthz` | Returns `{"status": "ok", "device", "window_size", "sample_count"}`. |
| `GET /last-sentiment` | Returns the rolling mean `sentiment_score`, `latest_score`, `sample_count`, latest `text`, and `scored_at`. |
| `GET /recent-sentiments?limit=10` | Returns up to `limit` (`1`–`100`) recent scored headlines and their `average_score`. |
| `POST /predict-sentiment` | Accepts `{"text": "..."}`, scores it with FinBERT, prepends to `recent_sentiments`, and returns the score + timestamp. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `torch`, `transformers`.
- **Model artifact**: `peyterho/finbert-sentiment-regression` (downloaded from Hugging Face on first startup).
- **Upstream callers**: `news-ingester` (`POST /predict-sentiment`).
- **Downstream consumers**: `market-signal` (`GET /last-sentiment`), `health-monitor` (`GET /healthz`).
- **Environment variables**: `SENTIMENT_WINDOW_SIZE` (default `10`).
