import math
from typing import Any

from market_signal.config import Settings


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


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
