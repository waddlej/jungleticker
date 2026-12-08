# market-signal

Numeric market signal aggregator combining news sentiment, equity indices, and VIX (`:8003`).

## Design

- **Role**: Polls `market-sentiment`, `market-indices`, and `time-service` concurrently (`asyncio.gather`) and produces a single normalized signal in `[-1.0, +1.0]`.
- **Separation of Concerns**: Owns only numeric signal computation and smoothing; all soundscape profile mapping and hysteresis live in `sound-player`.
- **Adaptive Cadence**: Polls every `2s` in `replay` mode (so the chart tracks simulated ticks closely) and `POLL_INTERVAL_SECONDS` (`15s`) in `live` mode. Resets EMA and staleness ages on mode/date/cycle changes.

## Algorithms

1. **Component Normalization** (`aggregator.py`):
   - **Sentiment** (base weight `0.40`): Clamped `sentiment_score` in `[-1.0, +1.0]`.
   - **Equities** (base weight `0.45`): Mean `percent_change` of non-`^VIX` indices, squashed smoothly via $\tanh(\overline{\Delta\%} / 2.0)$.
   - **VIX** (base weight `0.15`): Inverted fear gauge via $-\tanh(\Delta\%_{\text{VIX}} / 10.0)$ so rising VIX pushes the signal negative.
2. **Time-Scaled Staleness Weight Decay**:
   - Tracks a fingerprint per component (`(scored_at, score)` for sentiment; `(symbol, updated_at, percent_change)` for equities/VIX).
   - When a component has no new data, its accumulated age increases by $\Delta t_{\text{wall}} \times \text{time\_scale}$ (freezes at `0` when `time-service` is paused).
   - Weight scales by $\text{decay\_factor} = 0.5^{\text{age} / T_{1/2}}$ (`WEIGHT_DECAY_HALF_LIFE_SECONDS`, default `1800s` = 30 simulated minutes), and the raw signal is the weighted average over active weights.
3. **Exponential Moving Average (EMA)**:
   - Smooths raw noise: $S_t = \alpha \cdot R_t + (1 - \alpha) \cdot S_{t-1}$ (`EMA_ALPHA`, default `0.30`).

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /healthz` | Returns health status, `smoothed_signal`, `data_mode`, `data_date`, and `updated_at`. |
| `GET /signal` | Returns `raw_signal`, `smoothed_signal`, `components` (including `age_seconds`, `decay_factor`, `effective_weight`), `data_mode`, `data_date`, `simulated_time`, `replay_cycle`, and `time_scale`. |
| `POST /poll` | Immediately runs one poll & aggregation cycle and returns the updated signal snapshot. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `httpx`.
- **Internal services**: `market-sentiment` (`GET /last-sentiment`), `market-indices` (`GET /indices`), `time-service` (`GET /time`).
- **Environment variables**: `SENTIMENT_URL`, `INDICES_URL`, `TIME_SERVICE_URL`, `POLL_INTERVAL_SECONDS` (`15`), `SENTIMENT_WEIGHT` (`0.40`), `EQUITY_WEIGHT` (`0.45`), `VIX_WEIGHT` (`0.15`), `EQUITY_PCT_SCALE` (`2.0`), `VIX_PCT_SCALE` (`10.0`), `EMA_ALPHA` (`0.30`), `WEIGHT_DECAY_HALF_LIFE_SECONDS` (`1800.0`).
