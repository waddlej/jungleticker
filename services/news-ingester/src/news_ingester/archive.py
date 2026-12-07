import logging
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from news_ingester.fetcher import NewsItem

logger = logging.getLogger(__name__)
_schema_ready = False

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS historical_news_items (
    historical_date TEXT NOT NULL,
    item_id TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL,
    published TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (historical_date, item_id)
);
CREATE INDEX IF NOT EXISTS idx_news_items_date_fetched
    ON historical_news_items (historical_date, fetched_at);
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


def save_items(
    database_url: str,
    historical_date: str,
    items: list[NewsItem],
) -> int:
    if not items:
        return 0
    now = datetime.now(UTC)
    rows = [
        (
            historical_date,
            item.id,
            item.source,
            item.title,
            item.link,
            item.published,
            now,
        )
        for item in items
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
                INSERT INTO historical_news_items (
                    historical_date, item_id, source, title, link, published, fetched_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (historical_date, item_id) DO NOTHING
                """,
                rows,
            )
        return len(rows)
    except psycopg.Error as exc:
        _schema_ready = False
        logger.warning("Failed to save news items to PostgreSQL: %s", exc)
        return 0


def load_day_items(
    database_url: str,
    historical_date: str | None = None,
    limit: int | None = None,
) -> list[NewsItem]:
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
                    SELECT item_id, source, title, link, published
                    FROM historical_news_items
                    WHERE historical_date = %s
                    ORDER BY published ASC, item_id ASC
                    """,
                    (historical_date,),
                )
            else:
                cur.execute(
                    """
                    SELECT item_id, source, title, link, published
                    FROM historical_news_items
                    ORDER BY fetched_at ASC, item_id ASC
                    """
                )
            rows = cur.fetchall()
    except psycopg.Error as exc:
        _schema_ready = False
        logger.warning("Failed to load news items from PostgreSQL: %s", exc)
        return []

    items = [
        NewsItem(
            id=row["item_id"],
            source=row["source"],
            title=row["title"],
            link=row["link"],
            published=row["published"],
        )
        for row in rows
    ]
    if limit is not None and limit > 0:
        return items[-limit:]
    return items


def load_day_batch(
    database_url: str,
    historical_date: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    items = load_day_items(database_url, historical_date=historical_date, limit=limit)
    if not items:
        return []
    return [
        {
            "recorded_at": datetime.now(UTC).isoformat(),
            "mode": "historical" if historical_date else "all",
            "historical_date": historical_date,
            "items": [asdict(item) for item in items],
        }
    ]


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
                       COUNT(*) AS headline_count
                FROM historical_news_items
                GROUP BY historical_date
                ORDER BY historical_date DESC
                """
            )
            return list(cur.fetchall())
    except psycopg.Error as exc:
        _schema_ready = False
        logger.warning("Failed to list archived news dates from PostgreSQL: %s", exc)
        return []
