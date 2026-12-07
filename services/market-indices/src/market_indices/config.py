import os
from dataclasses import dataclass, field

DEFAULT_INDEX_SYMBOLS = [
    "^GSPC",  # S&P 500
    "^DJI",  # Dow Jones Industrial Average
    "^IXIC",  # NASDAQ Composite
    "^RUT",  # Russell 2000
    "^VIX",  # CBOE Volatility Index
]


def _parse_symbols(raw: str | None) -> list[str]:
    if not raw:
        return list(DEFAULT_INDEX_SYMBOLS)
    return [sym.strip() for sym in raw.split(",") if sym.strip()]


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
    index_symbols: list[str] = field(
        default_factory=lambda: _parse_symbols(os.getenv("INDEX_SYMBOLS"))
    )
    poll_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
    )
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "15.0"))
    )
    time_service_url: str = field(
        default_factory=lambda: os.getenv(
            "TIME_SERVICE_URL", "http://time-service/time"
        )
    )
    historical_date: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("HISTORICAL_DATE"))
    )
    historical_interval: str = field(
        default_factory=lambda: os.getenv("HISTORICAL_INTERVAL", "5m")
    )
    database_url: str | None = field(
        default_factory=lambda: _clean_optional(
            os.getenv(
                "DATABASE_URL",
                "postgresql://jungleticker:jungleticker@postgres:5432/jungleticker",
            )
        )
    )
    fetch_log_enabled: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("FETCH_LOG_ENABLED"), True)
    )
    replay_mode: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("REPLAY_MODE"), False)
    )
    replay_interval_seconds: float = field(
        default_factory=lambda: float(os.getenv("REPLAY_INTERVAL_SECONDS", "5.0"))
    )
    replay_loop: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("REPLAY_LOOP"), True)
    )


settings = Settings()
