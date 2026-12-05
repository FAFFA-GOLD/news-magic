"""Tests for story-level deduplication."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from ai_news.dedup import (
    normalize_title_for_dedup,
    select_entries_for_processing,
    titles_are_same_story,
    token_jaccard,
)
from ai_news.text_utils import normalize_article_url
from ai_news.feeds import FeedEntry


def _entry(title: str, url: str, *, source: str = "S1") -> FeedEntry:
    return FeedEntry(
        source=source,
        url=url,
        title=title,
        rss_summary=None,
        published_at=datetime.now(timezone.utc),
    )


class TestUrlNormalize(unittest.TestCase):
    def test_strips_tracking_params(self) -> None:
        a = "https://example.com/post?utm_source=x&id=1"
        b = "https://example.com/post?id=1"
        self.assertEqual(normalize_article_url(a), normalize_article_url(b))

    def test_strips_trailing_slash(self) -> None:
        self.assertEqual(
            normalize_article_url("https://www.Example.com/foo/"),
            normalize_article_url("https://example.com/foo"),
        )


class TestTitleSimilarity(unittest.TestCase):
    def test_same_story_different_outlets(self) -> None:
        a = "OpenAI launches GPT-5 with new reasoning features"
        b = "OpenAI launches GPT-5 with new reasoning — The Verge"
        self.assertTrue(titles_are_same_story(a, b, threshold=0.75))

    def test_different_stories(self) -> None:
        a = "Anthropic raises $2B for Claude expansion"
        b = "Google updates Gemini Flash pricing for developers"
        self.assertFalse(titles_are_same_story(a, b, threshold=0.75))

    def test_japanese_headlines_overlap(self) -> None:
        a = "OpenAIがGPT-5を発表、推論能力を強化"
        b = "OpenAIがGPT-5を発表 推論能力を大幅に強化"
        self.assertGreater(token_jaccard(a, b), 0.4)

    def test_normalize_strips_source_suffix(self) -> None:
        self.assertEqual(
            normalize_title_for_dedup("Big AI deal - TechCrunch"),
            normalize_title_for_dedup("Big AI deal | Reuters"),
        )


class TestSelectEntries(unittest.TestCase):
    def test_backfills_after_story_dupes(self) -> None:
        entries = [
            _entry("Acme launches Model X", "https://a.com/1"),
            _entry("Acme launches Model X - Wired", "https://b.com/2", source="S2"),
            _entry("Unrelated robotics paper", "https://c.com/3", source="S3"),
        ]
        selected, skipped = select_entries_for_processing(
            entries,
            skip_urls=set(),
            threshold=0.75,
            enabled=True,
        )
        self.assertEqual(skipped, 1)
        self.assertEqual(len(selected), 2)
        self.assertEqual(selected[0].entry.url, "https://a.com/1")
        self.assertEqual(selected[1].entry.url, "https://c.com/3")
        self.assertEqual(len(selected[0].related_sources), 1)
        self.assertEqual(selected[0].related_sources[0][1], "https://b.com/2")

    def test_backfill_from_deeper_pool(self) -> None:
        """When a headline duplicate is dropped, a later unique entry fills the slot."""
        entries = [
            _entry(
                "OpenAI ships realtime API for voice agents",
                "https://ex.com/b",
            ),
            _entry(
                "OpenAI ships realtime API for voice agents - TechCrunch",
                "https://ex.com/b-dup",
                source="S2",
            ),
            _entry(
                "Anthropic publishes Claude computer-use benchmark",
                "https://ex.com/c",
            ),
            _entry(
                "EU approves strict rules on general-purpose AI",
                "https://ex.com/d",
            ),
            _entry(
                "Stability AI releases open weights for video model",
                "https://ex.com/e",
            ),
        ]
        selected, skipped = select_entries_for_processing(
            entries,
            skip_urls=set(),
            threshold=0.75,
            enabled=True,
        )
        self.assertEqual(skipped, 1)
        self.assertEqual(len(selected), 4)
        urls = [s.entry.url for s in selected]
        self.assertEqual(
            set(urls),
            {
                "https://ex.com/b",
                "https://ex.com/c",
                "https://ex.com/d",
                "https://ex.com/e",
            },
        )

    def test_disabled_passes_through(self) -> None:
        entries = [
            _entry("Same headline", "https://a.com/1"),
            _entry("Same headline - Other", "https://a.com/2"),
        ]
        selected, skipped = select_entries_for_processing(
            entries,
            skip_urls=set(),
            threshold=0.75,
            enabled=False,
        )
        self.assertEqual(skipped, 0)
        self.assertEqual(len(selected), 2)


if __name__ == "__main__":
    unittest.main()