import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) JungleTicker-StockAnomalies/0.1"


@dataclass(frozen=True)
class StockBar:
    symbol: str
    price: float
    previous_close: float
    percent_change: float
    bar_return_pct: float
    volume: float
    bar_timestamp: str
    historical_date: str | None = None


def _build_bars_from_chart(
    symbol: str,
    result: dict,
    target_day: date | None = None,
) -> list[StockBar]:
    meta = result.get("meta") or {}
    timestamps = result.get("timestamp") or []
    quote_block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quote_block.get("close") or []
    volumes = quote_block.get("volume") or []

    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    points: list[tuple[datetime, float, float]] = []
    for ts, close_val, vol_val in zip(timestamps, closes, volumes, strict=False):
        if close_val is None:
            continue
        dt = datetime.fromtimestamp(int(ts), tz=UTC)
        points.append((dt, float(close_val), float(vol_val or 0.0)))

    if not points:
        return []

    if target_day is not None:
        # Use last close strictly before target_day as previous_close when available
        prior = [p[1] for p in points if p[0].date() < target_day]
        if prior:
            prev_close = prior[-1]
        points = [p for p in points if p[0].date() == target_day]
        if not points:
            return []

    if prev_close is None or float(prev_close) == 0:
        prev_close = points[0][1]
    prev_close_f = float(prev_close)

    bars: list[StockBar] = []
    last_price: float | None = None
    for dt, price, volume in points:
        pct_change = ((price - prev_close_f) / prev_close_f) * 100.0
        bar_ret = (
            ((price - last_price) / last_price) * 100.0
            if last_price is not None and last_price != 0
            else 0.0
        )
        bars.append(
            StockBar(
                symbol=symbol,
                price=round(price, 4),
                previous_close=round(prev_close_f, 4),
                percent_change=round(pct_change, 4),
                bar_return_pct=round(bar_ret, 4),
                volume=round(volume, 2),
                bar_timestamp=dt.isoformat(),
                historical_date=target_day.isoformat() if target_day else None,
            )
        )
        last_price = price

    return bars


async def fetch_live_bars(
    client: httpx.AsyncClient,
    symbol: str,
    interval: str = "5m",
) -> list[StockBar]:
    url = YAHOO_CHART_URL.format(symbol=quote(symbol, safe=""))
    try:
        response = await client.get(
            url,
            params={"interval": interval, "range": "1d"},
            headers={"User-Agent": USER_AGENT},
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Failed to fetch live bars for %s: %s", symbol, exc)
        return []

    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        return []
    return _build_bars_from_chart(symbol, results[0], target_day=None)


async def fetch_historical_bars(
    client: httpx.AsyncClient,
    symbol: str,
    historical_date: str,
    interval: str = "5m",
) -> list[StockBar]:
    target_day = date.fromisoformat(historical_date)
    start_dt = datetime(
        target_day.year, target_day.month, target_day.day, tzinfo=UTC
    ) - timedelta(days=4)
    end_dt = datetime(
        target_day.year, target_day.month, target_day.day, tzinfo=UTC
    ) + timedelta(days=1)

    url = YAHOO_CHART_URL.format(symbol=quote(symbol, safe=""))
    try:
        response = await client.get(
            url,
            params={
                "period1": int(start_dt.timestamp()),
                "period2": int(end_dt.timestamp()),
                "interval": interval,
            },
            headers={"User-Agent": USER_AGENT},
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "Failed to fetch historical %s bars for %s on %s: %s",
            interval,
            symbol,
            historical_date,
            exc,
        )
        return []

    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        return []
    return _build_bars_from_chart(symbol, results[0], target_day=target_day)
