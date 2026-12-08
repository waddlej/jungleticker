# market-indices

Market index collector, `5m` historical bar archiver, and synchronized replay service (`:8002`).

## Design

- **Role**: Fetches intraday/daily quotes for `^GSPC`, `^DJI`, `^IXIC`, `^RUT`, and `^VIX` from Yahoo Finance in `live` mode, and replays archived `5m` bars in lockstep with `time-service` in `replay` mode.
- **Persistence**: Stores `5m` bars in PostgreSQL (`historical_index_bars`, `index_fetch_log`) so each historical day is fetched once and replayed offline.
- **Cycle Isolation**: Clears `state.quotes` at the start of each new `replay_cycle` so end-of-day quotes do not bleed into the next cycle's morning.

## Algorithms

1. **Percentage Change & Intraday Bar Extraction** (`fetcher.py`):
   - Computes `change = price - previous_close` and `percent_change = (change / previous_close) * 100`.
   - For dates within the last `58` days (`INTRADAY_MAX_AGE_DAYS`), fetches `5m` Yahoo chart bars for the target UTC day; falls back to `1d` daily closes for older dates.
2. **Clock-Synced Replay** (`main.py`):
   - Polls `time-service` for `mode`, `historical_date`, `simulated_time`, `replay_cycle`, and `time_scale`.
   - Advances `applied_idx` through timestamp-ordered `5m` batches while `bar_timestamp <= simulated_time`.
   - Falls back to local timer-driven replay if `time-service` is unreachable.

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /healthz` | Returns health status, `mode`, `historical_date`, `symbols`, `tracked_count`, `replayed_batches`, and `last_poll_at`. |
| `GET /mode` | Returns `mode`, `historical_date`, `replay_interval_seconds`, `simulated_time`, and `replay_cycle`. |
| `POST /mode` | Switches between `live` and `replay` locally. |
| `GET /indices` | Returns `mode`, `historical_date`, `time_scale`, `simulated_time`, `replay_cycle`, and `indices` quote list. |
| `GET /indices/{symbol}` | Returns the latest quote for a single index symbol (e.g. `^GSPC`). |
| `POST /poll?date=YYYY-MM-DD&interval=5m&refresh=false` | Polls live quotes or downloads/archives a historical date. |
| `GET /archive/dates` | Lists archived dates, tick counts, and bar intervals in PostgreSQL. |
| `GET /fetch-log?limit=50` | Returns recent index fetch log records from PostgreSQL. |
| `POST /replay?date=YYYY-MM-DD&delay_seconds=5.0&limit=` | Manually steps through archived index ticks. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `httpx`, `psycopg[binary]`.
- **Internal services**: `time-service` (`GET /time`), `postgres` (`5432`).
- **External APIs**: Yahoo Finance v8 Chart API (`query1.finance.yahoo.com/v8/finance/chart/{symbol}`).
- **Environment variables**: `INDEX_SYMBOLS` (`^GSPC,^DJI,^IXIC,^RUT,^VIX`), `TIME_SERVICE_URL`, `DATABASE_URL`, `POLL_INTERVAL_SECONDS` (`60`), `HISTORICAL_DATE`, `HISTORICAL_INTERVAL` (`5m`), `REPLAY_MODE`, `REPLAY_INTERVAL_SECONDS` (`5.0`), `REPLAY_LOOP` (`true`).
