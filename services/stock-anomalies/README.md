# stock-anomalies

S&P 500 intraday anomaly detector that fires positive/negative trigger events to `sound-player` (`:8007`).

## Design

- **Watchlist**: Monitors 20 top S&P 500 leaders and major SPDR Sector ETFs (`DEFAULT_WATCHLIST`) via Yahoo Finance `5m` regular-session bars without hitting rate limits.
- **PostgreSQL Caching**: Archives downloaded `5m` stock bars in `historical_stock_bars` (`archive.py`) so historical replays run offline.
- **Clock & Mode Sync**: Polls `time-service` for `mode`, `historical_date`, `simulated_time`, and `replay_cycle`; resets detector state, bars, and anomaly history on mode/date/cycle changes.
- **Catch-Up Protection**: When catching up multiple due replay ticks (e.g. after downloading a day), silently warms up rolling detector windows on skipped ticks and only fires triggers for the latest due tick.

## Algorithms

1. **Intraday Bar Returns** (`fetcher.py`):
   - Computes daily `percent_change` vs. `previous_close` and 5-minute `bar_return_pct` vs. the prior intraday bar (`0.0` on the opening bar so overnight gaps do not trigger fake `5m` flash moves).
2. **Five Anomaly Detectors** (`AnomalyDetector.evaluate` in `detector.py`):
   - **Flash 5m Move**: $|\text{bar\_return\_pct}| \ge 2.0\%$.
   - **Rolling Z-Score**: $|(r_t - \mu) / \sigma| \ge 3.0$ over the prior `ZSCORE_WINDOW` (`20`) bars (self-calibrates per stock volatility).
   - **Volume Spike + Direction**: $\text{volume} / \overline{\text{volume}} \ge 3.0$ with $|\text{bar\_return\_pct}| \ge 0.5\%$.
   - **S&P 500 Divergence**: $|\text{stock}\% - \text{GSPC}\%| \ge 3.0\%$ (only fires positive when the stock is green, negative when the stock is red, and only when `market-indices` is on the matching mode/date).
   - **Daily Threshold Crossings**: Fires once per symbol/direction/cycle when crossing `±5%` or `±8%` intraday.
3. **Cooldown & Volume Scaling**:
   - Enforces `PER_SYMBOL_COOLDOWN_SECONDS` (`300s` simulated/wall time) per `(symbol, anomaly_type)` and scales trigger volume in `[0.6, 1.0]` by severity.

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /healthz` | Returns health status, `mode`, `historical_date`, `watchlist_count`, `anomalies_recorded`, `triggers_sent`, and `last_poll_at`. |
| `GET /anomalies?limit=50` | Returns up to `limit` (`1`–`200`) recent detected anomalies. |
| `GET /watchlist` | Returns the monitored symbol list and latest `5m` bar per symbol. |
| `POST /poll` | Manually triggers a live watchlist poll and anomaly evaluation. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `httpx`, `psycopg[binary]`.
- **Internal services**: `time-service` (`GET /time`), `market-indices` (`GET /indices`), `sound-player` (`POST /triggers`), `postgres` (`5432`).
- **External APIs**: Yahoo Finance v8 Chart API (`query1.finance.yahoo.com/v8/finance/chart/{symbol}`).
- **Environment variables**: `WATCHLIST_SYMBOLS`, `TIME_SERVICE_URL`, `INDICES_URL`, `TRIGGER_URL`, `TRIGGER_API_KEY`, `DATABASE_URL`, `POLL_INTERVAL_SECONDS` (`60`), `HISTORICAL_INTERVAL` (`5m`), `FLASH_MOVE_PCT` (`2.0`), `ZSCORE_WINDOW` (`20`), `ZSCORE_THRESHOLD` (`3.0`), `VOLUME_SPIKE_RATIO` (`3.0`), `VOLUME_MIN_MOVE_PCT` (`0.5`), `DIVERGENCE_PCT` (`3.0`), `DAILY_THRESHOLDS_PCT` (`5.0,8.0`), `PER_SYMBOL_COOLDOWN_SECONDS` (`300.0`).
