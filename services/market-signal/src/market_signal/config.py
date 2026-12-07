import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    sentiment_url: str = field(
        default_factory=lambda: os.getenv(
            "SENTIMENT_URL", "http://market-sentiment/last-sentiment"
        )
    )
    indices_url: str = field(
        default_factory=lambda: os.getenv(
            "INDICES_URL", "http://market-indices/indices"
        )
    )
    time_service_url: str = field(
        default_factory=lambda: os.getenv(
            "TIME_SERVICE_URL", "http://time-service/time"
        )
    )
    poll_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("POLL_INTERVAL_SECONDS", "15"))
    )
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "10.0"))
    )
    sentiment_weight: float = field(
        default_factory=lambda: float(os.getenv("SENTIMENT_WEIGHT", "0.40"))
    )
    equity_weight: float = field(
        default_factory=lambda: float(os.getenv("EQUITY_WEIGHT", "0.45"))
    )
    vix_weight: float = field(
        default_factory=lambda: float(os.getenv("VIX_WEIGHT", "0.15"))
    )
    equity_pct_scale: float = field(
        default_factory=lambda: float(os.getenv("EQUITY_PCT_SCALE", "2.0"))
    )
    vix_pct_scale: float = field(
        default_factory=lambda: float(os.getenv("VIX_PCT_SCALE", "10.0"))
    )
    ema_alpha: float = field(
        default_factory=lambda: float(os.getenv("EMA_ALPHA", "0.30"))
    )
    weight_decay_half_life_seconds: float = field(
        default_factory=lambda: float(
            os.getenv("WEIGHT_DECAY_HALF_LIFE_SECONDS", "1800.0")
        )
    )


settings = Settings()
