import os
import secrets
from dataclasses import dataclass, field


def _clean_optional(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    return raw.strip()


def _parse_emails(raw: str | None) -> set[str]:
    if not raw:
        return set()
    return {email.strip().lower() for email in raw.split(",") if email.strip()}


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
    hysteresis: float = field(
        default_factory=lambda: float(os.getenv("HYSTERESIS", "0.05"))
    )
    google_client_id: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("GOOGLE_CLIENT_ID"))
    )
    google_client_secret: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("GOOGLE_CLIENT_SECRET"))
    )
    oauth_redirect_uri: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("OAUTH_REDIRECT_URI"))
    )
    session_secret_key: str = field(
        default_factory=lambda: (
            os.getenv("SESSION_SECRET_KEY") or secrets.token_urlsafe(32)
        )
    )
    allowed_emails: set[str] = field(
        default_factory=lambda: _parse_emails(os.getenv("ALLOWED_EMAILS"))
    )
    trigger_api_key: str | None = field(
        default_factory=lambda: _clean_optional(os.getenv("TRIGGER_API_KEY"))
    )

    @property
    def oauth_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


settings = Settings()
