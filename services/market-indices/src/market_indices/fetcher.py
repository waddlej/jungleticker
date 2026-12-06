import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) JungleTicker-MarketIndices/0.1"

DEFAULT_NAMES = {
    "^GSPC": "S&P 500",
    "^DJI": "Dow Jones Industrial Average",
    "^IXIC": "NASDAQ Composite",
    "^RUT": "Russell 2000",
    "^VIX": "CBOE Volatility Index",
}

INTRADAY_MAX_AGE_DAYS = 58


@dataclass(frozen=True)
class IndexQuote:
    symbol: str
    name: str
    price: float
    previous_close: float
    change: float
    percent_change: float
    currency: str
    market_state: str
    updated_at: str
    historical_date: str | None = None


def parse_iso_date(value: str) -> date:
    return date.fromisoformat(value)


def _extract_historical_prices(
    result: dict, target_day: date
) -> tuple[float, float, str] | None:
    timestamps = result.get("timestamp") or []
    quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quotes.get("close") or []

    daily_closes: list[tuple[date, float]] = []
    for ts, close_val in zip(timestamps, closes, strict=False):
        if close_val is None:
            continue
        day = datetime.fromtimestamp(int(ts), tz=UTC).date()
        if day <= target_day:
            daily_closes.append((day, float(close_val)))

    if len(daily_closes) < 2:
        return None

    matched_day, price = daily_closes[-1]
    _, prev_close = daily_closes[-2]
    if prev_close == 0:
        return None
    return price, prev_close, matched_day.isoformat()


def _extract_intraday_bars(
    result: dict,
    symbol: str,
    target_day: date,
    interval: str,
) -> list[IndexQuote]:
    meta = result.get("meta") or {}
    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    if prev_close in (None, 0):
        return []

    prev_close_f = float(prev_close)
    name = (
        meta.get("shortName")
        or meta.get("longName")
        or DEFAULT_NAMES.get(symbol, symbol)
    )
    currency = meta.get("currency") or "USD"

    timestamps = result.get("timestamp") or []
    quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quotes.get("close") or []

    bars: list[IndexQuote] = []
    for ts, close_val in zip(timestamps, closes, strict=False):
        if close_val is None:
            continue
        bar_dt = datetime.fromtimestamp(int(ts), tz=UTC)
        if bar_dt.date() != target_day:
            continue
        price_f = float(close_val)
        change = price_f - prev_close_f
        pct_change = (change / prev_close_f) * 100.0
        bars.append(
            IndexQuote(
                symbol=symbol,
                name=name,
                price=round(price_f, 4),
                previous_close=round(prev_close_f, 4),
                change=round(change, 4),
                percent_change=round(pct_change, 4),
                currency=currency,
                market_state=f"HISTORICAL_{interval.upper()}",
                updated_at=bar_dt.isoformat(),
                historical_date=target_day.isoformat(),
            )
        )
    return bars


async def fetch_historical_bars(
    client: httpx.AsyncClient,
    symbol: str,
    historical_date: str,
    interval: str = "5m",
) -> tuple[list[IndexQuote], str]:
    """Fetch intraday bars (e.g. 5m) for recent historical dates, falling back to 1d."""
    target_day = parse_iso_date(historical_date)
    age_days = (datetime.now(UTC).date() - target_day).days

    if interval != "1d" and 0 <= age_days <= INTRADAY_MAX_AGE_DAYS:
        url = YAHOO_CHART_URL.format(symbol=quote(symbol, safe=""))
        start_dt = datetime(
            target_day.year, target_day.month, target_day.day, tzinfo=UTC
        )
        end_dt = start_dt + timedelta(days=1)
        try:
            response = await client.get(
                url,
                params={
                    "interval": interval,
                    "period1": int(start_dt.timestamp()),
                    "period2": int(end_dt.timestamp()),
                },
                headers={"User-Agent": USER_AGENT},
                follow_redirects=True,
            )
            response.raise_for_status()
            payload = response.json()
            results = (payload.get("chart") or {}).get("result") or []
            if results:
                bars = _extract_intraday_bars(results[0], symbol, target_day, interval)
                if bars:
                    return bars, interval
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "Intraday (%s) fetch failed for %s on %s, falling back to 1d: %s",
                interval,
                symbol,
                historical_date,
                exc,
            )

    daily = await fetch_index(client, symbol, historical_date=historical_date)
    return ([daily], "1d") if daily is not None else ([], "1d")


async def fetch_index(
    client: httpx.AsyncClient,
    symbol: str,
    historical_date: str | None = None,
) -> IndexQuote | None:
    url = YAHOO_CHART_URL.format(symbol=quote(symbol, safe=""))
    target_day: date | None = None

    if historical_date:
        target_day = parse_iso_date(historical_date)
        start_dt = datetime(
            target_day.year, target_day.month, target_day.day, tzinfo=UTC
        ) - timedelta(days=10)
        end_dt = datetime(
            target_day.year, target_day.month, target_day.day, tzinfo=UTC
        ) + timedelta(days=2)
        params: dict[str, str | int] = {
            "interval": "1d",
            "period1": int(start_dt.timestamp()),
            "period2": int(end_dt.timestamp()),
        }
    else:
        params = {"interval": "1d", "range": "5d"}

    try:
        response = await client.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Failed to fetch index %s: %s", symbol, exc)
        return None

    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        logger.warning("No chart data returned for %s", symbol)
        return None

    result = results[0]
    meta = result.get("meta") or {}

    if target_day is not None:
        extracted = _extract_historical_prices(result, target_day)
        if extracted is None:
            logger.warning(
                "Insufficient historical data for %s on %s", symbol, historical_date
            )
            return None
        price_f, prev_close_f, matched_date = extracted
        market_state = "HISTORICAL"
    else:
        price = meta.get("regularMarketPrice")
        prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
        if price is None or prev_close in (None, 0):
            logger.warning("Incomplete price data for %s", symbol)
            return None
        price_f = float(price)
        prev_close_f = float(prev_close)
        matched_date = None
        market_state = meta.get("marketState") or "UNKNOWN"

    change = price_f - prev_close_f
    pct_change = (change / prev_close_f) * 100.0

    name = (
        meta.get("shortName")
        or meta.get("longName")
        or DEFAULT_NAMES.get(symbol, symbol)
    )

    return IndexQuote(
        symbol=symbol,
        name=name,
        price=round(price_f, 4),
        previous_close=round(prev_close_f, 4),
        change=round(change, 4),
        percent_change=round(pct_change, 4),
        currency=meta.get("currency") or "USD",
        market_state=market_state,
        updated_at=datetime.now(UTC).isoformat(),
        historical_date=matched_date,
    )
