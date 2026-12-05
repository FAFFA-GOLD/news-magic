"""Cheap story-level deduplication before LLM summarization."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from ai_news.feeds import FeedEntry

_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "for",
        "to",
        "of",
        "in",
        "on",
        "with",
        "at",
        "by",
        "from",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "has",
        "have",
        "its",
        "new",
        "how",
        "why",
        "what",
        "all",
        "about",
        "after",
        "over",
        "into",
        "that",
        "this",
        "will",
        "can",
        "may",
        "not",
        "but",
        "your",
        "you",
        "we",
        "they",
        "their",
        "our",
        "ai",
        "via",
        "says",
        "said",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}|[0-9]+(?:\.[0-9]+)?")


def _ascii_fold(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def normalize_title_for_dedup(title: str) -> str:
    """Normalize headline text for similarity checks."""
    text = title.strip()
    if " - " in text:
        text = text.split(" - ", 1)[0].strip()
    if " | " in text:
        text = text.split(" | ", 1)[0].strip()
    text = _ascii_fold(text).lower()
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def significant_title_tokens(title: str) -> frozenset[str]:
    norm = normalize_title_for_dedup(title)
    tokens = _TOKEN_RE.findall(norm)
    return frozenset(t for t in tokens if t not in _STOPWORDS and len(t) > 2)


def title_sequence_ratio(a: str, b: str) -> float:
    na = normalize_title_for_dedup(a)
    nb = normalize_title_for_dedup(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def token_jaccard(a: str, b: str) -> float:
    ta = significant_title_tokens(a)
    tb = significant_title_tokens(b)
    if not ta or not tb:
        return 0.0
    overlap = len(ta & tb)
    union = len(ta | tb)
    return overlap / union if union else 0.0


def titles_are_same_story(
    a: str,
    b: str,
    *,
    threshold: float,
) -> bool:
    """Return True when two headlines likely describe the same story."""
    seq = title_sequence_ratio(a, b)
    if seq >= threshold:
        return True
    jac = token_jaccard(a, b)
    if seq >= threshold - 0.12 and jac >= 0.45:
        return True
    if jac >= 0.62 and seq >= 0.55:
        return True
    na = normalize_title_for_dedup(a)
    nb = normalize_title_for_dedup(b)
    if len(na) >= 24 and len(nb) >= 24:
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if shorter in longer and token_jaccard(a, b) >= 0.35:
            return True
    return False


@dataclass
class StoryDeduplicator:
    """Tracks stories already selected in one pipeline run."""

    threshold: float = 0.75
    _titles: list[str] = field(default_factory=list)
    _alternates: dict[int, list[tuple[str, str]]] = field(default_factory=dict)

    def find_duplicate_index(self, entry: FeedEntry) -> int | None:
        for i, kept_title in enumerate(self._titles):
            if titles_are_same_story(entry.title, kept_title, threshold=self.threshold):
                return i
        return None

    def register_kept(self, entry: FeedEntry) -> int:
        self._titles.append(entry.title)
        idx = len(self._titles) - 1
        self._alternates[idx] = []
        return idx

    def register_alternate(self, keeper_idx: int, entry: FeedEntry) -> None:
        self._alternates.setdefault(keeper_idx, []).append((entry.source, entry.url))

    def alternates_for(self, keeper_idx: int) -> list[tuple[str, str]]:
        return list(self._alternates.get(keeper_idx, []))


@dataclass(frozen=True)
class SelectedFeedEntry:
    entry: FeedEntry
    related_sources: tuple[tuple[str, str], ...] = ()


def select_entries_for_processing(
    entries: list[FeedEntry],
    *,
    skip_urls: set[str],
    threshold: float,
    target_unique_count: int | None = None,
    enabled: bool = True,
) -> tuple[list[SelectedFeedEntry], int]:
    """
  Pick feed entries to summarize.

  When story dedup is enabled, near-duplicate headlines are skipped and
  additional later entries are considered so the run still aims for the same
  number of unique stories as without dedup (notion URL skips excluded).
    """
    notion_eligible = [e for e in entries if e.url not in skip_urls]
    target = (
        target_unique_count
        if target_unique_count is not None
        else len(notion_eligible)
    )
    if not enabled or target <= 0:
        return (
            [SelectedFeedEntry(entry=e) for e in notion_eligible[:target]],
            0,
        )

    deduper = StoryDeduplicator(threshold=threshold)
    selected: list[SelectedFeedEntry] = []
    skipped_story_dupes = 0
    keeper_indices: list[int] = []

    for entry in entries:
        if entry.url in skip_urls:
            continue
        dup_idx = deduper.find_duplicate_index(entry)
        if dup_idx is not None:
            deduper.register_alternate(dup_idx, entry)
            skipped_story_dupes += 1
            print(
                f"[SKIP] Story duplicate of #{dup_idx + 1}: "
                f"{entry.title[:55]} ({entry.source})"
            )
            continue

        keeper_idx = deduper.register_kept(entry)
        keeper_indices.append(keeper_idx)
        selected.append(SelectedFeedEntry(entry=entry))
        if len(selected) >= target:
            break

    for i, sel in enumerate(selected):
        keeper_idx = keeper_indices[i]
        alts = deduper.alternates_for(keeper_idx)
        if alts:
            selected[i] = SelectedFeedEntry(
                entry=sel.entry,
                related_sources=tuple(alts),
            )

    if len(selected) < target:
        print(
            f"[WARN] Story dedup: wanted {target} unique articles, "
            f"only {len(selected)} available in pool"
        )

    return selected, skipped_story_dupes