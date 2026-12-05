"""Unit tests for feeds.yaml loading."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_news.feeds import FeedDefinition, load_feed_definitions


class TestLoadFeedDefinitions(unittest.TestCase):
    def test_enabled_default_and_filtering(self) -> None:
        yaml_text = """
feeds:
  - source: A
    url: https://example.com/a
  - source: B
    url: https://example.com/b
    enabled: false
  - source: C
    url: https://example.com/c
    enabled: true
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(yaml_text)
            path = Path(f.name)
        try:
            enabled = load_feed_definitions(path, enabled_only=True)
            self.assertEqual([d.source for d in enabled], ["A", "C"])
            all_defs = load_feed_definitions(path, enabled_only=False)
            self.assertEqual(len(all_defs), 3)
            by_name = {d.source: d for d in all_defs}
            self.assertTrue(by_name["A"].enabled)
            self.assertFalse(by_name["B"].enabled)
        finally:
            path.unlink()

    def test_max_entries_override(self) -> None:
        yaml_text = """
feeds:
  - source: Limited
    url: https://example.com/lim
    max_entries: 5
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(yaml_text)
            path = Path(f.name)
        try:
            defs = load_feed_definitions(path)
            self.assertEqual(defs[0].max_entries, 5)
        finally:
            path.unlink()

    def test_invalid_max_entries_raises(self) -> None:
        yaml_text = """
feeds:
  - source: Bad
    url: https://example.com/bad
    max_entries: 0
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(yaml_text)
            path = Path(f.name)
        try:
            with self.assertRaises(ValueError):
                load_feed_definitions(path)
        finally:
            path.unlink()

    def test_pool_limit_uses_per_feed_cap_times_multiplier(self) -> None:
        from ai_news.feeds import collect_recent_entries

        feed_a = FeedDefinition(
            source="A",
            url="https://example.com/a.xml",
            max_entries=10,
        )
        settings = mock.Mock(
            feeds_path=Path("/dev/null"),
            max_entries_per_feed=25,
            collect_pool_multiplier=3,
            hours_window=24,
        )
        captured: list[int] = []

        def fake_fetch(meta, _settings, *, since, max_entries=None):
            captured.append(max_entries if max_entries is not None else -1)
            return []

        with mock.patch(
            "ai_news.feeds.load_feed_definitions", return_value=[feed_a]
        ):
            with mock.patch("ai_news.feeds.fetch_feed_entries", side_effect=fake_fetch):
                collect_recent_entries(settings)
        self.assertEqual(captured, [30])

    def test_fetch_uses_per_feed_max_entries(self) -> None:
        from datetime import datetime, timezone

        from ai_news.config import Settings
        from ai_news.feeds import fetch_feed_entries

        feed = FeedDefinition(
            source="Test",
            url="https://example.com/feed",
            max_entries=2,
        )
        settings = mock.Mock(max_entries_per_feed=25)
        entries = [mock.Mock(link=f"https://x/{i}", title=f"T{i}") for i in range(10)]
        for i, e in enumerate(entries):
            e.published_parsed = None
            e.updated_parsed = None
            e.summary = None
            e.description = None

        parsed = mock.Mock(entries=entries)
        since = datetime(2000, 1, 1, tzinfo=timezone.utc)

        with mock.patch("ai_news.feeds.requests.get") as get_mock:
            get_mock.return_value.raise_for_status = lambda: None
            get_mock.return_value.content = b"<rss/>"
            with mock.patch("ai_news.feeds.feedparser.parse", return_value=parsed):
                with mock.patch(
                    "ai_news.feeds.normalize_feed_title", side_effect=lambda t, *_: t
                ):
                    result = fetch_feed_entries(feed, settings, since=since)
        self.assertEqual(len(result), 2)


if __name__ == "__main__":
    unittest.main()