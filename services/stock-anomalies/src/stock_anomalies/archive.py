import logging
from datetime import UTC
from typing import Any

import psycopg
from psycopg.rows import dict_row

from stock_anomalies.fetcher import StockBar

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS historical_stock_bars (
    historical_date DATE NOT NULL,
    bar_timestamp TIMESTAMPTZ NOT NULL,
    symbol TEXT NOT NULL,
    price DOUBLE PRECISION NOT NULL,
    previous_close DOUBLE PRECISION NOT NULL,
    percent_change DOUBLE PRECISION NOT NULL,
    bar_return_pct DOUBLE PRECISION NOT NULL,
    volume DOUBLE PRECISION NOT NULL,
    interval TEXT NOT NULL DEFAULT '5m',
    PRIMARY KEY (historical_date, bar_timestamp, symbol)
);

CREATE INDEX IF NOT EXISTS idx_stock_bars_date_ts
    ON historical_stock_bars (historical_date, bar_timestamp);
"""


def _ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA_SQL)


def init_db(database_url: str) -> None:
    try:
        with psycopg.connect(database_url, autocommit=True) as conn:
            _ensure_schema(conn)
        logger.info("PostgreSQL schema ready for stock-anomalies")
    except Exception:
        logger.exception("Failed to initialize PostgreSQL schema for stock-anomalies")


def save_bars(
    database_url: str,
    historical_date: str,
    bars: list[StockBar],
    interval: str = "5m",
) -> int:
    if not bars:
        return 0
    try:
        with psycopg.connect(database_url) as conn:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO historical_stock_bars (
                        historical_date, bar_timestamp, symbol,
                        price, previous_close, percent_change,
                        bar_return_pct, volume, interval
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (historical_date, bar_timestamp, symbol) DO UPDATE SET
                        price = EXCLUDED.price,
                        previous_close = EXCLUDED.previous_close,
                        percent_change = EXCLUDED.percent_change,
                        bar_return_pct = EXCLUDED.bar_return_pct,
                        volume = EXCLUDED.volume,
                        interval = EXCLUDED.interval
                    """,
                    [
                        (
                            historical_date,
                            b.bar_timestamp,
                            b.symbol,
                            b.price,
                            b.previous_close,
                            b.percent_change,
                            b.bar_return_pct,
                            b.volume,
                            interval,
                        )
                        for b in bars
                    ],
                )
            conn.commit()
        return len(bars)
    except Exception:
        logger.exception("Failed to save stock bars to PostgreSQL")
        return 0


def load_day_batches(
    database_url: str,
    historical_date: str | None = None,
) -> list[dict[str, Any]]:
    try:
        with psycopg.connect(database_url, row_factory=dict_row) as conn:
            _ensure_schema(conn)
            if historical_date:
                rows = conn.execute(
                    """
                    SELECT historical_date, bar_timestamp, symbol, price,
                           previous_close, percent_change, bar_return_pct, volume
                    FROM historical_stock_bars
                    WHERE historical_date = %s
                    ORDER BY bar_timestamp ASC, symbol ASC
                    """,
                    (historical_date,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT historical_date, bar_timestamp, symbol, price,
                           previous_close, percent_change, bar_return_pct, volume
                    FROM historical_stock_bars
                    WHERE historical_date = (
                        SELECT MAX(historical_date) FROM historical_stock_bars
                    )
                    ORDER BY bar_timestamp ASC, symbol ASC
                    """
                ).fetchall()
    except Exception:
        logger.exception("Failed to load stock bars from PostgreSQL")
        return []

    batches_by_ts: dict[str, dict[str, Any]] = {}
    for row in rows:
        ts_iso = row["bar_timestamp"].astimezone(UTC).isoformat()
        date_iso = row["historical_date"].isoformat()
        batch = batches_by_ts.setdefault(
            ts_iso,
            {
                "recorded_at": ts_iso,
                "historical_date": date_iso,
                "bars": [],
            },
        )
        batch["bars"].append(
            {
                "symbol": row["symbol"],
                "price": row["price"],
                "previous_close": row["previous_close"],
                "percent_change": row["percent_change"],
                "bar_return_pct": row["bar_return_pct"],
                "volume": row["volume"],
                "bar_timestamp": ts_iso,
                "historical_date": date_iso,
            }
        )
    return list(batches_by_ts.values())
