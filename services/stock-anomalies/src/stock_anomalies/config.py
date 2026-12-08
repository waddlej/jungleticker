import os
from dataclasses import dataclass, field

# Top S&P 500 leaders + major SPDR Sector ETFs (rate-limit-safe default watchlist)
DEFAULT_WATCHLIST: list[str] = [
    "NVDA",
    "AAPL",
    "MSFT",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "JPM",
    "LLY",
    "XOM",
    "UNH",
    "V",
    "WMT",
    "MA",
    "HD",
    "XLK",
    "XLF",
    "XLE",
    "XLV",
    "XLI",
]


def _parse_symbols(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return list(DEFAULT_WATCHLIST)
    return [sym.strip().upper() for sym in raw.split(",") if sym.strip()]


def _parse_floats(raw: str | None, default: list[float]) -> list[float]:
    if not raw or not raw.strip():
        return list(default)
    vals: list[float] = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            vals.append(float(part))
    return sorted(vals) if vals else list(default)


def _clean_optional(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    return raw.strip()


@dataclass(frozen=True)
class Settings:
    watchlist: list[str] = field(
        default_factory=lambda: _parse_symbols(os.getenv("WATCHLIST_SYMBOLS"))
    )
    time_service_url: str = field(
        default_factory=lambda: os.getenv(
            "TIME_SERVICE_URL", "http://time-service/time"
        )
    )
    indices_url: str = field(
        default_factory=lambda: os.getenv(
            "INDICES_URL", "http://market-indices/indices"
        )
    )
    trigger_url: str = field(
        default_factory=lambda: os.getenv("TRIGGER_URL", "http://sound-player/triggers")
    )
    trigger_api_key: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("TRIGGER_API_KEY"))
    )
    database_url: str | None = field(
        default_factory=lambda: _clean_optional(
            os.getenv(
                "DATABASE_URL",
                "postgresql://jungleticker:jungleticker@postgres:5432/jungleticker",
            )
        )
    )
    poll_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
    )
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "15.0"))
    )
    historical_interval: str = field(
        default_factory=lambda: os.getenv("HISTORICAL_INTERVAL", "5m")
    )
    flash_move_pct: float = field(
        default_factory=lambda: float(os.getenv("FLASH_MOVE_PCT", "2.0"))
    )
    zscore_window: int = field(
        default_factory=lambda: int(os.getenv("ZSCORE_WINDOW", "20"))
    )
    zscore_threshold: float = field(
        default_factory=lambda: float(os.getenv("ZSCORE_THRESHOLD", "3.0"))
    )
    volume_spike_ratio: float = field(
        default_factory=lambda: float(os.getenv("VOLUME_SPIKE_RATIO", "3.0"))
    )
    volume_min_move_pct: float = field(
        default_factory=lambda: float(os.getenv("VOLUME_MIN_MOVE_PCT", "0.5"))
    )
    divergence_pct: float = field(
        default_factory=lambda: float(os.getenv("DIVERGENCE_PCT", "3.0"))
    )
    daily_thresholds_pct: list[float] = field(
        default_factory=lambda: _parse_floats(
            os.getenv("DAILY_THRESHOLDS_PCT"), [5.0, 8.0]
        )
    )
    per_symbol_cooldown_seconds: float = field(
        default_factory=lambda: float(os.getenv("PER_SYMBOL_COOLDOWN_SECONDS", "300.0"))
    )
    max_anomaly_history: int = field(
        default_factory=lambda: int(os.getenv("MAX_ANOMALY_HISTORY", "200"))
    )


settings = Settings()
