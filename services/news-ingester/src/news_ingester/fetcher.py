import hashlib
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import quote_plus

import feedparser
import httpx

logger = logging.getLogger(__name__)

USER_AGENT = "JungleTicker-NewsIngester/0.1 (+https://github.com/jungleticker)"
GOOGLE_NEWS_RSS_URL = (
    "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"
)


@dataclass(frozen=True)
class NewsItem:
    id: str
    source: str
    title: str
    link: str
    published: str


def parse_iso_date(value: str) -> date:
    return date.fromisoformat(value)


def build_historical_feed_url(query: str, target_day: date) -> str:
    next_day = target_day + timedelta(days=1)
    dated_query = (
        f"({query}) after:{target_day.isoformat()} before:{next_day.isoformat()}"
    )
    return GOOGLE_NEWS_RSS_URL.format(query=quote_plus(dated_query))


def _make_item_id(entry: feedparser.FeedParserDict) -> str:
    raw = entry.get("id") or entry.get("link") or entry.get("title") or ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


async def fetch_feed(
    client: httpx.AsyncClient, feed_url: str, max_items: int
) -> list[NewsItem]:
    try:
        response = await client.get(
            feed_url,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Failed to fetch RSS feed %s: %s", feed_url, exc)
        return []

    parsed = feedparser.parse(response.text)
    source = parsed.feed.get("title") or feed_url
    items: list[NewsItem] = []

    for entry in parsed.entries[:max_items]:
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        items.append(
            NewsItem(
                id=_make_item_id(entry),
                source=source,
                title=title,
                link=(entry.get("link") or "").strip(),
                published=(entry.get("published") or "").strip(),
            )
        )

    return items
