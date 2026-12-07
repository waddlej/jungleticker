import logging
from collections import defaultdict
from dataclasses import asdict
from typing import Any

import psycopg
from psycopg.rows import dict_row

from market_indices.fetcher import IndexQuote

logger = logging.getLogger(__name__)
_schema_ready = False

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS historical_index_bars (
    historical_date TEXT NOT NULL,
    bar_timestamp TIMESTAMPTZ NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL,
    price DOUBLE PRECISION NOT NULL,
    previous_close DOUBLE PRECISION NOT NULL,
    change DOUBLE PRECISION NOT NULL,
    percent_change DOUBLE PRECISION NOT NULL,
    currency TEXT NOT NULL,
    market_state TEXT NOT NULL,
    interval TEXT NOT NULL,
    PRIMARY KEY (historical_date, bar_timestamp, symbol)
);
CREATE INDEX IF NOT EXISTS idx_index_bars_date_ts
    ON historical_index_bars (historical_date, bar_timestamp);
"""


def init_db(database_url: str) -> bool:
    global _schema_ready
    try:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(SCHEMA_SQL)
        _schema_ready = True
        return True
    except psycopg.Error as exc:
        _schema_ready = False
        logger.warning("Could not initialize PostgreSQL schema: %s", exc)
        return False


def _ensure_schema(conn: psycopg.Connection) -> None:
    global _schema_ready
    if not _schema_ready:
        conn.execute(SCHEMA_SQL)
        _schema_ready = True


def save_bars(
    database_url: str,
    historical_date: str,
    bars: list[IndexQuote],
    interval: str,
) -> int:
    if not bars:
        return 0
    rows = [
        (
            historical_date,
            bar.updated_at,
            bar.symbol,
            bar.name,
            bar.price,
            bar.previous_close,
            bar.change,
            bar.percent_change,
            bar.currency,
            bar.market_state,
            interval,
        )
        for bar in bars
    ]
    global _schema_ready
    try:
        with (
            psycopg.connect(database_url, autocommit=True) as conn,
            conn.cursor() as cur,
        ):
            _ensure_schema(conn)
            cur.executemany(
                """
                INSERT INTO historical_index_bars (
                    historical_date, bar_timestamp, symbol, name, price,
                    previous_close, change, percent_change, currency,
                    market_state, interval
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (historical_date, bar_timestamp, symbol) DO NOTHING
                """,
                rows,
            )
        return len(rows)
    except psycopg.Error as exc:
        _schema_ready = False
        logger.warning("Failed to save index bars to PostgreSQL: %s", exc)
        return 0


def _group_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    modes: dict[tuple[str, str], str] = {}
    for row in rows:
        ts_iso = row["bar_timestamp"].isoformat()
        day = row["historical_date"]
        key = (day, ts_iso)
        modes[key] = "live" if row["interval"] == "live" else "historical"
        quote = IndexQuote(
            symbol=row["symbol"],
            name=row["name"],
            price=float(row["price"]),
            previous_close=float(row["previous_close"]),
            change=float(row["change"]),
            percent_change=float(row["percent_change"]),
            currency=row["currency"],
            market_state=row["market_state"],
            updated_at=ts_iso,
            historical_date=day if row["interval"] != "live" else None,
        )
        grouped[key].append(asdict(quote))

    return [
        {
            "recorded_at": ts_iso,
            "mode": modes[(day, ts_iso)],
            "historical_date": day,
            "quotes": quotes,
        }
        for (day, ts_iso), quotes in grouped.items()
    ]


def load_day_batches(
    database_url: str,
    historical_date: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    global _schema_ready
    try:
        with (
            psycopg.connect(
                database_url, autocommit=True, row_factory=dict_row
            ) as conn,
            conn.cursor() as cur,
        ):
            _ensure_schema(conn)
            if historical_date:
                cur.execute(
                    """
                    SELECT historical_date, bar_timestamp, symbol, name, price,
                           previous_close, change, percent_change, currency,
                           market_state, interval
                    FROM historical_index_bars
                    WHERE historical_date = %s
                    ORDER BY bar_timestamp ASC, symbol ASC
                    """,
                    (historical_date,),
                )
            else:
                cur.execute(
                    """
                    SELECT historical_date, bar_timestamp, symbol, name, price,
                           previous_close, change, percent_change, currency,
                           market_state, interval
                    FROM historical_index_bars
                    ORDER BY bar_timestamp ASC, symbol ASC
                    """
                )
            rows = cur.fetchall()
    except psycopg.Error as exc:
        _schema_ready = False
        logger.warning("Failed to load index bars from PostgreSQL: %s", exc)
        return []

    batches = _group_rows(rows)
    if limit is not None and limit > 0:
        return batches[-limit:]
    return batches


def list_archived_dates(database_url: str) -> list[dict[str, Any]]:
    global _schema_ready
    try:
        with (
            psycopg.connect(
                database_url, autocommit=True, row_factory=dict_row
            ) as conn,
            conn.cursor() as cur,
        ):
            _ensure_schema(conn)
            cur.execute(
                """
                SELECT historical_date,
                       COUNT(DISTINCT bar_timestamp) AS ticks,
                       COUNT(*) AS total_quotes,
                       MIN(interval) AS interval
                FROM historical_index_bars
                GROUP BY historical_date
                ORDER BY historical_date DESC
                """
            )
            return list(cur.fetchall())
    except psycopg.Error as exc:
        _schema_ready = False
        logger.warning("Failed to list archived index dates from PostgreSQL: %s", exc)
        return []
