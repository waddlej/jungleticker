import math
from dataclasses import asdict, dataclass
from typing import Any

from market_signal.config import Settings


@dataclass(frozen=True)
class SoundProfile:
    id: str
    label: str
    description: str
    min_score: float
    max_score: float


SOUND_PROFILES: list[SoundProfile] = [
    SoundProfile(
        id="monsoon_storm",
        label="Monsoon Storm",
        description="Heavy downpour, rolling thunder, and howling wind (strong bearish / panic).",
        min_score=-1.0,
        max_score=-0.50,
    ),
    SoundProfile(
        id="gathering_storm",
        label="Gathering Storm",
        description="Rising wind, distant thunder, and restless insects (mild bearish).",
        min_score=-0.50,
        max_score=-0.15,
    ),
    SoundProfile(
        id="ambient_jungle",
        label="Ambient Jungle",
        description="Steady rainforest ambience, crickets, and soft rustling leaves (neutral).",
        min_score=-0.15,
        max_score=0.15,
    ),
    SoundProfile(
        id="calm_forest",
        label="Calm Forest",
        description="Peaceful rainforest with soft birdsong and a gentle stream (mild bullish).",
        min_score=0.15,
        max_score=0.50,
    ),
    SoundProfile(
        id="sunny_canopy",
        label="Sunny Canopy",
        description="Bright, lively morning jungle chorus and gentle breeze (strong bullish).",
        min_score=0.50,
        max_score=1.0,
    ),
]


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def select_sound_profile(
    score: float,
    current_profile: SoundProfile | None,
    hysteresis: float,
) -> SoundProfile:
    clamped = _clamp(score)

    # Stay in the current profile if the score is still within the hysteresis buffer
    # around its boundaries so background audio does not flicker on minor noise.
    if current_profile is not None and hysteresis > 0:
        low_bound = (
            -math.inf
            if current_profile.min_score <= -1.0
            else current_profile.min_score - hysteresis
        )
        high_bound = (
            math.inf
            if current_profile.max_score >= 1.0
            else current_profile.max_score + hysteresis
        )
        if low_bound <= clamped <= high_bound:
            return current_profile

    for profile in SOUND_PROFILES:
        if clamped < profile.max_score:
            return profile
    return SOUND_PROFILES[-1]


def compute_signal(
    sentiment_payload: dict[str, Any] | None,
    indices_payload: dict[str, Any] | None,
    cfg: Settings,
) -> tuple[float | None, dict[str, Any]]:
    components: dict[str, Any] = {
        "sentiment": None,
        "equities": None,
        "vix": None,
    }
    weighted_terms: list[tuple[float, float]] = []

    # 1. News sentiment score (already roughly in [-1, 1])
    if sentiment_payload and sentiment_payload.get("sentiment_score") is not None:
        raw_sent = float(sentiment_payload["sentiment_score"])
        norm_sent = _clamp(raw_sent)
        components["sentiment"] = {
            "raw_score": round(raw_sent, 4),
            "normalized": round(norm_sent, 4),
            "text": sentiment_payload.get("text"),
            "scored_at": sentiment_payload.get("scored_at"),
        }
        weighted_terms.append((norm_sent, cfg.sentiment_weight))

    # 2. Market indices (equities + VIX)
    indices = (indices_payload or {}).get("indices") or []
    equity_pcts: list[float] = []
    vix_pct: float | None = None

    for item in indices:
        symbol = (item.get("symbol") or "").upper()
        pct = item.get("percent_change")
        if pct is None:
            continue
        if symbol == "^VIX":
            vix_pct = float(pct)
        else:
            equity_pcts.append(float(pct))

    if equity_pcts:
        avg_equity_pct = sum(equity_pcts) / len(equity_pcts)
        norm_equity = math.tanh(avg_equity_pct / cfg.equity_pct_scale)
        components["equities"] = {
            "count": len(equity_pcts),
            "avg_percent_change": round(avg_equity_pct, 4),
            "normalized": round(norm_equity, 4),
        }
        weighted_terms.append((norm_equity, cfg.equity_weight))

    if vix_pct is not None:
        # Rising VIX indicates higher fear/volatility -> negative contribution
        norm_vix = -math.tanh(vix_pct / cfg.vix_pct_scale)
        components["vix"] = {
            "percent_change": round(vix_pct, 4),
            "normalized": round(norm_vix, 4),
        }
        weighted_terms.append((norm_vix, cfg.vix_weight))

    total_weight = sum(w for _, w in weighted_terms)
    if total_weight <= 0:
        return None, components

    raw_signal = sum(val * w for val, w in weighted_terms) / total_weight
    return round(_clamp(raw_signal), 4), components


def profiles_as_dicts() -> list[dict[str, Any]]:
    return [asdict(p) for p in SOUND_PROFILES]
