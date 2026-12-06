import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    signal_url: str = field(
        default_factory=lambda: os.getenv("SIGNAL_URL", "http://market-signal/signal")
    )
    poll_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("POLL_INTERVAL_SECONDS", "5"))
    )
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "10.0"))
    )
    max_signal_history: int = field(
        default_factory=lambda: int(os.getenv("MAX_SIGNAL_HISTORY", "300"))
    )
    max_trigger_history: int = field(
        default_factory=lambda: int(os.getenv("MAX_TRIGGER_HISTORY", "100"))
    )
    default_trigger_cooldown_seconds: float = field(
        default_factory=lambda: float(
            os.getenv("DEFAULT_TRIGGER_COOLDOWN_SECONDS", "5.0")
        )
    )
    sounds_dir: str = field(
        default_factory=lambda: os.getenv("SOUNDS_DIR", "/app/assets/sounds")
    )


settings = Settings()
