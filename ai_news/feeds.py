"""Load and parse RSS/Atom feeds."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import feedparser
import requests
import yaml

from ai_news.config import Settings
from ai_news.text_utils import clean_rss_text, normalize_article_url, normalize_feed_title


@dataclass
class FeedEntry:
    source: str
    url: str
    title: str
    rss_summary: str | None
    published_at: datetime | None


@dataclass(frozen=True)
class FeedDefinition:
    source: str
    url: str
    enabled: bool = True
    max_entries: int | None = None


def feed_entry_cap(feed_meta: FeedDefinition, settings: Settings) -> int:
    """Per-feed RSS cap before COLLECT_POOL_MULTIPLIER (YAML max_entries or global default)."""
    if feed_meta.max_entries is not None:
        return feed_meta.max_entries
    return settings.max_entries_per_feed


def _parse_feed_item(item: Any) -> FeedDefinition | None:
    if not isinstance(item, dict):
        return None
    source = item.get("source")
    url = item.get("url")
    if not source or not url:
        return None
    enabled = item.get("enabled", True)
    if enabled is not None and not isinstance(enabled, bool):
        raise ValueError(f"feeds.yaml: 'enabled' must be boolean for feed {source!r}")
    max_entries = item.get("max_entries")
    if max_entries is not None:
        if not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError(
                f"feeds.yaml: 'max_entries' must be a positive integer for feed {source!r}"
            )
    return FeedDefinition(
        source=str(source),
        url=str(url),
        enabled=True if enabled is None else bool(enabled),
        max_entries=max_entries,
    )


def load_feed_definitions(
    path: Path, *, enabled_only: bool = True
) -> list[FeedDefinition]:
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    feeds = data.get("feeds") or []
    if not isinstance(feeds, list):
        raise ValueError("feeds.yaml: 'feeds' must be a list")
    parsed: list[FeedDefinition] = []
    for item in feeds:
        definition = _parse_feed_item(item)
        if definition is None:
            continue
        if enabled_only and not definition.enabled:
            continue
        parsed.append(definition)
    return parsed


def parse_published(entry: Any) -> Optional[datetime]:
    struct = getattr(entry, "published_parsed", None) or getattr(
        entry, "updated_parsed", None
    )
    if struct:
        return datetime(*struct[:6], tzinfo=timezone.utc)
    return None


def strip_html_snippet(html: str | None) -> str | None:
    if not html:
        return None
    import re

    text = re.sub(r"<[^>]+>", " ", html)
    return clean_rss_text(text)


def fetch_feed_entries(
    feed_meta: FeedDefinition,
    settings: Settings,
    *,
    since: datetime,
    max_entries: int | None = None,
) -> list[FeedEntry]:
    source = feed_meta.source
    url = feed_meta.url
    print(f"=== Fetching: {source} ({url}) ===")

    limit = (
        max_entries
        if max_entries is not None
        else feed_entry_cap(feed_meta, settings)
    )

    try:
        resp = requests.get(
            url,
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (compatible; AI-News-Pipeline/2.0)"},
        )
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
    except Exception as exc:
        print(f"[WARN] feed failed: {source} ({exc!r})")
        return []

    entries: list[FeedEntry] = []
    for entry in getattr(parsed, "entries", [])[:limit]:
        link = getattr(entry, "link", None)
        title = getattr(entry, "title", None)
        if not link or not title:
            continue
        published = parse_published(entry)
        if published and published < since:
            continue
        summary = strip_html_snippet(getattr(entry, "summary", None)) or strip_html_snippet(
            getattr(entry, "description", None)
        )
        entries.append(
            FeedEntry(
                source=source,
                url=link.strip(),
                title=normalize_feed_title(title.strip(), source, entry),
                rss_summary=summary,
                published_at=published,
            )
        )

    print(f" -> {len(entries)} entries in window")
    return entries


def collect_recent_entries(settings: Settings) -> list[FeedEntry]:
    since = datetime.now(timezone.utc) - timedelta(hours=settings.hours_window)
    feed_defs = load_feed_definitions(settings.feeds_path, enabled_only=True)
    all_entries: list[FeedEntry] = []
    seen_urls: set[str] = set()
    multiplier = settings.collect_pool_multiplier
    for meta in feed_defs:
        base_cap = feed_entry_cap(meta, settings)
        pool_limit = base_cap * multiplier
        for item in fetch_feed_entries(
            meta, settings, since=since, max_entries=pool_limit
        ):
            norm_url = normalize_article_url(item.url)
            if norm_url in seen_urls:
                continue
            seen_urls.add(norm_url)
            all_entries.append(item)
    return all_entries