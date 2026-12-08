import os
from dataclasses import dataclass, field

DEFAULT_HEALTH_TARGETS: list[tuple[str, str]] = [
    ("time-service", "http://time-service/healthz"),
    ("market-sentiment", "http://market-sentiment/healthz"),
    ("news-ingester", "http://news-ingester/healthz"),
    ("market-indices", "http://market-indices/healthz"),
    ("market-signal", "http://market-signal/healthz"),
    ("sound-player", "http://sound-player/healthz"),
    ("stock-anomalies", "http://stock-anomalies/healthz"),
]


def _parse_targets(raw: str | None) -> list[tuple[str, str]]:
    if not raw or not raw.strip():
        return list(DEFAULT_HEALTH_TARGETS)
    parsed: list[tuple[str, str]] = []
    for entry in raw.split(","):
        item = entry.strip()
        if not item or "=" not in item:
            continue
        name, url = item.split("=", 1)
        name, url = name.strip(), url.strip()
        if name and url:
            parsed.append((name, url))
    return parsed or list(DEFAULT_HEALTH_TARGETS)


@dataclass(frozen=True)
class Settings:
    targets: list[tuple[str, str]] = field(
        default_factory=lambda: _parse_targets(os.getenv("HEALTH_TARGETS"))
    )
    poll_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("POLL_INTERVAL_SECONDS", "10"))
    )
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "5.0"))
    )
    max_log_entries: int = field(
        default_factory=lambda: int(os.getenv("MAX_LOG_ENTRIES", "300"))
    )
    base_path: str = field(
        default_factory=lambda: (
            "/" + os.getenv("BASE_PATH", "").strip("/")
            if os.getenv("BASE_PATH", "").strip("/")
            else ""
        )
    )


settings = Settings()
