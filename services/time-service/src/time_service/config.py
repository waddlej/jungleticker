import os
from dataclasses import dataclass, field


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _clean_optional(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    return raw.strip()


@dataclass(frozen=True)
class Settings:
    historical_date: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("HISTORICAL_DATE"))
    )
    replay_mode: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("REPLAY_MODE"), False)
    )
    market_timezone: str = field(
        default_factory=lambda: os.getenv("MARKET_TIMEZONE", "America/New_York")
    )
    day_start_local: str = field(
        default_factory=lambda: os.getenv("DAY_START_LOCAL", "09:30")
    )
    day_end_local: str = field(
        default_factory=lambda: os.getenv("DAY_END_LOCAL", "16:05")
    )
    day_start_utc: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("DAY_START_UTC"))
    )
    day_end_utc: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("DAY_END_UTC"))
    )
    step_seconds: float = field(
        default_factory=lambda: float(os.getenv("STEP_SECONDS", "300.0"))
    )
    replay_interval_seconds: float = field(
        default_factory=lambda: float(os.getenv("REPLAY_INTERVAL_SECONDS", "15.0"))
    )
    replay_loop: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("REPLAY_LOOP"), True)
    )


settings = Settings()
