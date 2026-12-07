import os
from dataclasses import dataclass, field

DEFAULT_RSS_FEEDS = [
    "https://finance.yahoo.com/news/rssindex",
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
    "https://feeds.content.dowjones.io/public/rss/mw_topstories",
]

DEFAULT_HISTORICAL_QUERY = (
    "stock market OR S&P 500 OR Nasdaq OR Federal Reserve OR earnings"
)


def _parse_feeds(raw: str | None) -> list[str]:
    if not raw:
        return list(DEFAULT_RSS_FEEDS)
    return [url.strip() for url in raw.split(",") if url.strip()]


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
    sentiment_url: str = field(
        default_factory=lambda: os.getenv(
            "SENTIMENT_URL", "http://market-sentiment/predict-sentiment"
        )
    )
    time_service_url: str = field(
        default_factory=lambda: os.getenv(
            "TIME_SERVICE_URL", "http://time-service/time"
        )
    )
    rss_feeds: list[str] = field(
        default_factory=lambda: _parse_feeds(os.getenv("RSS_FEEDS"))
    )
    poll_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
    )
    max_items_per_feed: int = field(
        default_factory=lambda: int(os.getenv("MAX_ITEMS_PER_FEED", "10"))
    )
    max_seen: int = field(default_factory=lambda: int(os.getenv("MAX_SEEN", "2000")))
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "15.0"))
    )
    historical_date: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("HISTORICAL_DATE"))
    )
    historical_news_query: str = field(
        default_factory=lambda: os.getenv(
            "HISTORICAL_NEWS_QUERY", DEFAULT_HISTORICAL_QUERY
        )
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
