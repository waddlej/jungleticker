# sound-player

FastAPI + Plotly Dash dashboard, Web Audio API equal-power soundscape mixer, and optional Google OAuth2 gateway (`:8004`).

## Design

- **Hybrid ASGI + WSGI**: FastAPI handles async signal polling, SSE (`/events`), audio file streaming, trigger ingestion, and Google OAuth2; Plotly Dash is mounted at `/` via `a2wsgi` (`WSGIMiddleware`).
- **Browser Audio Persistence**: Dash updates charts and tables via `dcc.Interval` without unmounting the page, while [audio_engine.js](src/sound_player/assets/audio_engine.js) keeps a continuous Web Audio `AudioContext` connected to `/events` via `EventSource`.
- **Startup Sound Discovery**: Scans `assets/sounds/loops/` and `assets/sounds/triggers/` (`positive/` & `negative/` subdirectories) once at startup.
- **Session Reset**: Clears `signal_history`, `trigger_history`, and cooldowns when `data_mode`, `data_date`, or `replay_cycle` changes.

## Algorithms

1. **Profile Selection with Hysteresis** (`mixer.py`):
   - Maps `smoothed_signal` to 1 of 5 soundscape profiles (`monsoon_storm`, `gathering_storm`, `ambient_jungle`, `calm_forest`, `sunny_canopy`).
   - Holds the current profile until the signal crosses `min - hysteresis` or `max + hysteresis` (`HYSTERESIS`, default `0.05`), preventing boundary flicker.
2. **Equal-Power Crossfading** (`compute_blend_weights`):
   - Interpolates between adjacent profile anchors (`-0.75, -0.325, 0.0, 0.325, 0.75`) using $g_i = \cos(\frac{\pi}{2} t)$ and $g_{i+1} = \sin(\frac{\pi}{2} t)$ so $g_i^2 + g_{i+1}^2 = 1.0$ (constant perceived loudness).
   - Browser ramps gains smoothly via `setTargetAtTime` only when a track's target weight changes.
3. **Polarity Trigger Pooling & Playback Deduplication** (`hub.py`, `audio_engine.js`):
   - When `POST /triggers` specifies `polarity` (`"positive"`/`"negative"`), only the first trigger in that category within the cooldown window selects a random asset and broadcasts audio (`play_audio: true`); concurrent same-polarity triggers still log in the table as `<polarity> (already playing)` so the UI log always matches heard audio.
4. **Chart Alignment** (`dashboard.py`):
   - Plots replay points on `Simulated Time (UTC)`, snapping trigger markers onto the nearest `Smoothed Signal` point and clamping pre-start triggers to the beginning of the line.

## API

| Method & Path | Description |
| :--- | :--- |
| `GET /` | Plotly Dash dashboard + Web Audio mixer UI. |
| `GET /healthz` | Public health check with OAuth status, history counts, SSE subscribers, and sound catalog. |
| `GET /state` | Full current snapshot (`current_signal`, `blend_weights`, `signal_history`, `trigger_history`, `sounds`). |
| `GET /sounds` | Lists discovered loop tracks, trigger tracks, and `positive`/`negative` trigger pools. |
| `GET /profiles` | Lists the 5 soundscape profiles and score bands. |
| `GET /sounds/{category}/{filename}` & `GET /sounds/triggers/{polarity}/{filename}` | Streams loop or trigger audio files. |
| `POST /triggers` | Accepts `{"polarity" \| "sound_id", "reason", "symbol", "volume", "cooldown_seconds", "timestamp"}` and broadcasts audio over SSE. |
| `GET /events` | SSE stream emitting `snapshot`, `signal`, and `trigger` events. |
| `GET /auth/login`, `/auth/callback`, `/auth/logout`, `/auth/me` | Google OAuth2 (OIDC + PKCE via `Authlib`) authentication endpoints. |

## Dependencies

- **Python packages** (`pyproject.toml`): `fastapi`, `uvicorn`, `dash`, `a2wsgi`, `httpx`, `authlib`, `itsdangerous`.
- **Internal services**: `market-signal` (`GET /signal`).
- **External services (optional)**: Google OAuth2 / OIDC (`accounts.google.com`).
- **Environment variables**: `SIGNAL_URL`, `POLL_INTERVAL_SECONDS` (`5`), `SOUNDS_DIR`, `HYSTERESIS` (`0.05`), `DEFAULT_TRIGGER_COOLDOWN_SECONDS` (`5.0`), `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `OAUTH_REDIRECT_URI`, `SESSION_SECRET_KEY`, `ALLOWED_EMAILS`, `TRIGGER_API_KEY`.
