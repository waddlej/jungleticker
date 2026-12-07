import math
from typing import Any

from market_signal.config import Settings


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def decay_factor(age_seconds: float, half_life_seconds: float) -> float:
    """Exponential decay in (0, 1] based on how long a component has had no new data."""
    if half_life_seconds <= 0 or age_seconds <= 0:
        return 1.0
    return 0.5 ** (age_seconds / half_life_seconds)


def compute_signal(
    sentiment_payload: dict[str, Any] | None,
    indices_payload: dict[str, Any] | None,
    cfg: Settings,
    component_ages: dict[str, float] | None = None,
) -> tuple[float | None, dict[str, Any]]:
    components: dict[str, Any] = {
        "sentiment": None,
        "equities": None,
        "vix": None,
    }
    weighted_terms: list[tuple[float, float]] = []
    ages = component_ages or {}

    # 1. News sentiment score (already roughly in [-1, 1])
    if sentiment_payload and sentiment_payload.get("sentiment_score") is not None:
        raw_sent = float(sentiment_payload["sentiment_score"])
        norm_sent = _clamp(raw_sent)
        sent_age = max(0.0, float(ages.get("sentiment", 0.0)))
        sent_decay = decay_factor(sent_age, cfg.weight_decay_half_life_seconds)
        sent_weight = cfg.sentiment_weight * sent_decay
        components["sentiment"] = {
            "raw_score": round(raw_sent, 4),
            "normalized": round(norm_sent, 4),
            "age_seconds": round(sent_age, 1),
            "decay_factor": round(sent_decay, 4),
            "effective_weight": round(sent_weight, 4),
            "text": sentiment_payload.get("text"),
            "scored_at": sentiment_payload.get("scored_at"),
        }
        weighted_terms.append((norm_sent, sent_weight))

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
        eq_age = max(0.0, float(ages.get("equities", 0.0)))
        eq_decay = decay_factor(eq_age, cfg.weight_decay_half_life_seconds)
        eq_weight = cfg.equity_weight * eq_decay
        components["equities"] = {
            "count": len(equity_pcts),
            "avg_percent_change": round(avg_equity_pct, 4),
            "normalized": round(norm_equity, 4),
            "age_seconds": round(eq_age, 1),
            "decay_factor": round(eq_decay, 4),
            "effective_weight": round(eq_weight, 4),
        }
        weighted_terms.append((norm_equity, eq_weight))

    if vix_pct is not None:
        # Rising VIX indicates higher fear/volatility -> negative contribution
        norm_vix = -math.tanh(vix_pct / cfg.vix_pct_scale)
        vix_age = max(0.0, float(ages.get("vix", 0.0)))
        vix_decay = decay_factor(vix_age, cfg.weight_decay_half_life_seconds)
        vix_weight = cfg.vix_weight * vix_decay
        components["vix"] = {
            "percent_change": round(vix_pct, 4),
            "normalized": round(norm_vix, 4),
            "age_seconds": round(vix_age, 1),
            "decay_factor": round(vix_decay, 4),
            "effective_weight": round(vix_weight, 4),
        }
        weighted_terms.append((norm_vix, vix_weight))

    total_weight = sum(w for _, w in weighted_terms)
    if total_weight <= 0:
        return None, components

    raw_signal = sum(val * w for val, w in weighted_terms) / total_weight
    return round(_clamp(raw_signal), 4), components
