# news-ingester

Financial RSS news poller, PostgreSQL archiver, and synchronized replay feeder (`:8001`).

## Design

- **Role**: Periodically polls financial RSS feeds in `live` mode, or replays archived headlines in lockstep with `time-service` in `replay` mode, forwarding each headline to `market-sentiment`.
- **Persistence**: Archives fetched headlines in PostgreSQL (`historical_news_items` and `news_fetch_log` tables) so past dates are downloaded once and replayed offline.
- **Interruptible Loop**: Uses `asyncio.Event` (`wake_event`) + `mode_version` so mode/date switches take effect immediately without waiting for the poll timer.

## Algorithms

1. **SHA-256 Deduplication** (`fetcher.py`, `main.py`):
   - Each RSS item gets a deterministic 16-char ID from `sha256(id | link | title)[:16]`.
   - `seen_ids` (`deque(maxlen=MAX_SEEN)`) prevents re-scoring duplicate headlines across live RSS polls.
2. **Timestamp-Scheduled Replay** (`_schedule_replay_items`):
   - Parses both ISO-8601 and RFC 2822 (`Mon, 23 Nov 2026 08:00:00 GMT`) `published` timestamps to UTC and sorts items chronologically.
   - Polls `time-service` for `simulated_time` and `replay_cycle`; sends each headline **once per cycle** when `published <= simulated_time`, resetting `sent_indices` at the start of each new `replay_cycle`.
3. **Auto-Download on Cache Miss**:
   - If a requested `historical_date` is absent from PostgreSQL, queries Google News RSS using `({query}) after:YYYY-MM-DD before:YYYY-MM-DD+1`, saves the batch to PostgreSQL, and caches `auto_fetched_dates`.

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /healthz` | Returns health status, `mode`, `historical_date`, `sent_count`, `replayed_batches`, `seen_cache_size`, and `last_poll_at`. |
| `GET /mode` | Returns `mode`, `historical_date`, and `replay_interval_seconds`. |
| `POST /mode` | Switches between `live` and `replay` locally (`{"mode", "historical_date", "replay_interval_seconds"}`). |
| `POST /poll?date=YYYY-MM-DD&refresh=false` | Triggers an immediate live RSS poll or fetches/archives a historical date. |
| `GET /archive/dates` | Lists historical dates and item counts stored in PostgreSQL. |
| `GET /fetch-log?limit=50` | Returns recent RSS fetch log records from PostgreSQL. |
| `POST /replay?date=YYYY-MM-DD&delay_seconds=0.5&item_delay_seconds=5.0&limit=` | Manually replays archived batches for a date. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `httpx`, `feedparser`, `psycopg[binary]`.
- **Internal services**: `time-service` (`GET /time`), `market-sentiment` (`POST /predict-sentiment`), `postgres` (`5432`).
- **External APIs**: Yahoo Finance RSS, CNBC RSS, MarketWatch RSS, Google News Search RSS.
- **Environment variables**: `SENTIMENT_URL`, `TIME_SERVICE_URL`, `DATABASE_URL`, `RSS_FEEDS`, `POLL_INTERVAL_SECONDS` (`60`), `MAX_ITEMS_PER_FEED` (`10`), `HISTORICAL_DATE`, `HISTORICAL_NEWS_QUERY`, `REPLAY_MODE`, `REPLAY_INTERVAL_SECONDS` (`5.0`), `REPLAY_LOOP` (`true`).
