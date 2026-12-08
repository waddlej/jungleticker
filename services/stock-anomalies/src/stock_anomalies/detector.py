import math
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from stock_anomalies.config import Settings
from stock_anomalies.fetcher import StockBar


@dataclass(frozen=True)
class AnomalyEvent:
    polarity: Literal["positive", "negative"]
    symbol: str
    anomaly_type: str
    reason: str
    volume: float
    timestamp: str


def _scale_volume(ratio: float) -> float:
    """Scale trigger volume in [0.6, 1.0] based on how far past threshold the move is."""
    return round(min(1.0, max(0.6, 0.6 + 0.2 * max(0.0, ratio - 1.0))), 2)


class AnomalyDetector:
    """Stateful per-symbol anomaly detector across 5 intraday signals."""

    def __init__(self, cfg: Settings) -> None:
        self._cfg = cfg
        self._returns: dict[str, deque[float]] = {}
        self._volumes: dict[str, deque[float]] = {}
        self._last_fired: dict[tuple[str, str], datetime] = {}
        self._crossed_daily: set[tuple[str, str, float]] = set()

    def reset(self) -> None:
        self._returns.clear()
        self._volumes.clear()
        self._last_fired.clear()
        self._crossed_daily.clear()

    def _can_fire(self, symbol: str, anomaly_type: str, now_dt: datetime) -> bool:
        key = (symbol, anomaly_type)
        prev = self._last_fired.get(key)
        if prev is not None:
            elapsed = (now_dt - prev).total_seconds()
            if 0 <= elapsed < self._cfg.per_symbol_cooldown_seconds:
                return False
        self._last_fired[key] = now_dt
        return True

    def evaluate(
        self,
        bar: StockBar,
        sp500_pct: float | None,
        now_dt: datetime,
    ) -> list[AnomalyEvent]:
        events: list[AnomalyEvent] = []
        sym = bar.symbol
        ret = bar.bar_return_pct
        vol = bar.volume

        ret_hist = self._returns.setdefault(sym, deque(maxlen=self._cfg.zscore_window))
        vol_hist = self._volumes.setdefault(sym, deque(maxlen=self._cfg.zscore_window))

        # 1. Flash 5m Move
        if abs(ret) >= self._cfg.flash_move_pct:
            polarity: Literal["positive", "negative"] = (
                "positive" if ret > 0 else "negative"
            )
            if self._can_fire(sym, "flash_move", now_dt):
                events.append(
                    AnomalyEvent(
                        polarity=polarity,
                        symbol=sym,
                        anomaly_type="flash_move",
                        reason=f"{sym} flash move {ret:+.2f}% in 5m (price ${bar.price:.2f})",
                        volume=_scale_volume(abs(ret) / self._cfg.flash_move_pct),
                        timestamp=bar.bar_timestamp,
                    )
                )

        # 2. Rolling Z-Score (compare against prior window before appending current bar)
        min_samples = max(5, self._cfg.zscore_window // 2)
        if len(ret_hist) >= min_samples:
            mean_r = sum(ret_hist) / len(ret_hist)
            var_r = sum((x - mean_r) ** 2 for x in ret_hist) / len(ret_hist)
            std_r = math.sqrt(var_r)
            if std_r > 1e-6:
                z = (ret - mean_r) / std_r
                if abs(z) >= self._cfg.zscore_threshold:
                    polarity = "positive" if z > 0 else "negative"
                    if self._can_fire(sym, "zscore", now_dt):
                        events.append(
                            AnomalyEvent(
                                polarity=polarity,
                                symbol=sym,
                                anomaly_type="zscore",
                                reason=f"{sym} rolling Z-score {z:+.2f}σ (5m {ret:+.2f}%)",
                                volume=_scale_volume(
                                    abs(z) / self._cfg.zscore_threshold
                                ),
                                timestamp=bar.bar_timestamp,
                            )
                        )

        # 3. Volume Spike + Direction
        if len(vol_hist) >= 5 and vol > 0:
            avg_vol = sum(vol_hist) / len(vol_hist)
            if avg_vol > 0:
                vol_ratio = vol / avg_vol
                if (
                    vol_ratio >= self._cfg.volume_spike_ratio
                    and abs(ret) >= self._cfg.volume_min_move_pct
                ):
                    polarity = "positive" if ret > 0 else "negative"
                    if self._can_fire(sym, "volume_spike", now_dt):
                        events.append(
                            AnomalyEvent(
                                polarity=polarity,
                                symbol=sym,
                                anomaly_type="volume_spike",
                                reason=(
                                    f"{sym} volume spike {vol_ratio:.1f}x avg "
                                    f"with {ret:+.2f}% move"
                                ),
                                volume=_scale_volume(
                                    vol_ratio / self._cfg.volume_spike_ratio
                                ),
                                timestamp=bar.bar_timestamp,
                            )
                        )

        # 4. Divergence vs. S&P 500 (^GSPC)
        if sp500_pct is not None:
            diff = bar.percent_change - sp500_pct
            if abs(diff) >= self._cfg.divergence_pct:
                is_pos_valid = diff > 0 and bar.percent_change > 0
                is_neg_valid = diff < 0 and bar.percent_change < 0
                if is_pos_valid or is_neg_valid:
                    polarity = "positive" if is_pos_valid else "negative"
                    if self._can_fire(sym, "sp500_divergence", now_dt):
                        events.append(
                            AnomalyEvent(
                                polarity=polarity,
                                symbol=sym,
                                anomaly_type="sp500_divergence",
                                reason=(
                                    f"{sym} ({bar.percent_change:+.2f}%) diverged "
                                    f"{diff:+.2f}% vs S&P 500 ({sp500_pct:+.2f}%)"
                                ),
                                volume=_scale_volume(
                                    abs(diff) / self._cfg.divergence_pct
                                ),
                                timestamp=bar.bar_timestamp,
                            )
                        )

        # 5. Daily Threshold Crossings (fires once per threshold per day/cycle)
        for thresh in self._cfg.daily_thresholds_pct:
            if bar.percent_change >= thresh:
                key = (sym, "positive", thresh)
                if key not in self._crossed_daily:
                    self._crossed_daily.add(key)
                    events.append(
                        AnomalyEvent(
                            polarity="positive",
                            symbol=sym,
                            anomaly_type="daily_threshold",
                            reason=f"{sym} crossed +{thresh:g}% daily gain ({bar.percent_change:+.2f}%)",
                            volume=_scale_volume(bar.percent_change / thresh),
                            timestamp=bar.bar_timestamp,
                        )
                    )
            elif bar.percent_change <= -thresh:
                key = (sym, "negative", thresh)
                if key not in self._crossed_daily:
                    self._crossed_daily.add(key)
                    events.append(
                        AnomalyEvent(
                            polarity="negative",
                            symbol=sym,
                            anomaly_type="daily_threshold",
                            reason=f"{sym} crossed -{thresh:g}% daily drop ({bar.percent_change:+.2f}%)",
                            volume=_scale_volume(abs(bar.percent_change) / thresh),
                            timestamp=bar.bar_timestamp,
                        )
                    )

        ret_hist.append(ret)
        if vol > 0:
            vol_hist.append(vol)

        return events
