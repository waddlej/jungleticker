# time-service

Shared simulation clock and unified `live`/`replay` mode control plane (`:8005`).

## Design

- **Role**: Single source of truth for whether JungleTicker is running in `live` or `replay` mode, what historical date is active, the current `simulated_time`, playback speed (`time_scale`), pause state, and `replay_cycle`.
- **Decoupling**: Eliminates peer-to-peer clock coupling between `news-ingester`, `market-indices`, `market-signal`, and `stock-anomalies`.
- **Thread Safety**: Guards all clock state transitions and monotonic anchors with a `threading.Lock`.

## Algorithms

1. **DST-Aware Market Day Bounds** (`_day_bounds`):
   - Computes `day_start` and `day_end` in `MARKET_TIMEZONE` (`America/New_York`, `09:30`–`16:05` local) using `zoneinfo.ZoneInfo` + `tzdata` and converts to UTC (`14:30–21:05 UTC` in winter EST, `13:30–20:05 UTC` in summer EDT), skipping empty pre-market hours.
   - Optional `day_start_utc` / `day_end_utc` overrides allow arbitrary UTC windows.
2. **Monotonic Clock Advancement & Wrap** (`SimulationClock._advance_unlocked`):
   - Uses `time.monotonic()` deltas scaled by $\text{time\_scale} = \text{step\_seconds} / \text{replay\_interval\_seconds}$ (e.g. `300s / 5s = 60.0x`).
   - When `simulated_time` passes `day_end` and `replay_loop=true`, wraps cleanly modulo `(day_end - day_start)` and increments `replay_cycle`.
   - Changing speed or pausing mid-replay preserves the current simulated timestamp (`same_replay_day`).

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /healthz` | Returns `{"status": "ok", ...}` plus the current clock snapshot. |
| `GET /time` | Returns `mode`, `historical_date`, `simulated_time`, `day_start`, `day_end`, `step_seconds`, `replay_interval_seconds`, `time_scale`, `replay_cycle`, `replay_loop`, and `paused`. |
| `GET /mode` | Alias of `GET /time`. |
| `POST /mode` | Switches `mode` (`"live"` / `"replay"`), `historical_date`, `replay_interval_seconds`, `step_seconds`, `day_start_utc`, `day_end_utc`, `replay_loop`, or `paused`. |
| `POST /pause` | Pauses the replay clock (`time_scale` becomes `0.0`). |
| `POST /resume` | Resumes the replay clock from its paused position. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `tzdata`.
- **Downstream consumers**: `market-indices`, `news-ingester`, `market-signal`, `stock-anomalies` (`GET /time`), `health-monitor` (`GET /healthz`).
- **Environment variables**: `HISTORICAL_DATE`, `REPLAY_MODE` (`false`), `MARKET_TIMEZONE` (`America/New_York`), `DAY_START_LOCAL` (`09:30`), `DAY_END_LOCAL` (`16:05`), `DAY_START_UTC`, `DAY_END_UTC`, `STEP_SECONDS` (`300.0`), `REPLAY_INTERVAL_SECONDS` (`15.0`), `REPLAY_LOOP` (`true`).
