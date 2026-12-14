"""Tests for Notion digest database upsert (mocked HTTP)."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from ai_news.notion_store import DIGEST_DATABASE_TITLE, NotionClient


class TestDiscoverChildDatabase(unittest.TestCase):
    def test_finds_matching_child_database(self) -> None:
        client = NotionClient("token", "articledb")
        with patch.object(client, "_request") as req:
            req.return_value = {
                "results": [
                    {"type": "paragraph", "id": "p1"},
                    {
                        "type": "child_database",
                        "id": "db-abc",
                        "child_database": {"title": DIGEST_DATABASE_TITLE},
                    },
                ],
                "has_more": False,
            }
            self.assertEqual(
                client.discover_child_database_id("parent", DIGEST_DATABASE_TITLE),
                "dbabc",
            )

    def test_returns_none_when_missing(self) -> None:
        client = NotionClient("token", "articledb")
        with patch.object(client, "_request") as req:
            req.return_value = {"results": [], "has_more": False}
            self.assertIsNone(client.discover_child_database_id("parent", "other"))


class TestResolveDigestDatabaseId(unittest.TestCase):
    def test_prefers_configured_id(self) -> None:
        client = NotionClient("token", "articledb")
        with patch.object(client, "discover_child_database_id") as discover:
            self.assertEqual(
                client.resolve_digest_database_id(
                    "parent", configured_id="4368e840-d889-810c-9d29-f89bb7e39e68"
                ),
                "4368e840d889810c9d29f89bb7e39e68",
            )
            discover.assert_not_called()


class TestUpsertDigest(unittest.TestCase):
    def test_uses_database_when_discovered(self) -> None:
        client = NotionClient("token", "articledb")
        blocks = [{"type": "paragraph", "paragraph": {"rich_text": []}}]
        with (
            patch.object(client, "resolve_digest_database_id", return_value="digestdb"),
            patch.object(
                client, "upsert_digest_in_database", return_value="page-1"
            ) as upsert_db,
            patch.object(client, "upsert_digest_page") as upsert_page,
        ):
            pid = client.upsert_digest(
                parent_page_id="parent",
                digest_database_id=None,
                title="AIダイジェスト 2026-12-14",
                date_iso="2026-12-14",
                blocks=blocks,
            )
            self.assertEqual(pid, "page-1")
            upsert_db.assert_called_once_with(
                digest_database_id="digestdb",
                title="AIダイジェスト 2026-12-14",
                date_iso="2026-12-14",
                blocks=blocks,
            )
            upsert_page.assert_not_called()

    def test_falls_back_to_child_page_with_warning(self) -> None:
        client = NotionClient("token", "articledb")
        blocks: list[dict] = []
        with (
            patch.object(client, "resolve_digest_database_id", return_value=None),
            patch.object(client, "upsert_digest_page", return_value="child-1") as upsert_page,
        ):
            with patch("builtins.print") as print_mock:
                pid = client.upsert_digest(
                    parent_page_id="parent",
                    digest_database_id=None,
                    title="AIダイジェスト 2026-12-14",
                    date_iso="2026-12-14",
                    blocks=blocks,
                )
            self.assertEqual(pid, "child-1")
            upsert_page.assert_called_once()
            warn_lines = " ".join(str(c[0][0]) for c in print_mock.call_args_list)
            self.assertIn("[WARN]", warn_lines)


class TestUpsertDigestInDatabase(unittest.TestCase):
    def test_creates_row_with_properties(self) -> None:
        client = NotionClient("token", "articledb")
        blocks = [{"type": "paragraph", "paragraph": {"rich_text": []}}]
        with (
            patch.object(client, "resolve_digest_row_page_id", return_value=None),
            patch.object(client, "_request") as req,
        ):
            req.return_value = {"id": "new-page"}
            page_id = client.upsert_digest_in_database(
                digest_database_id="digestdb",
                title="AIダイジェスト 2026-12-14",
                date_iso="2026-12-14",
                blocks=blocks,
            )
            self.assertEqual(page_id, "new-page")
            req.assert_called_once()
            call = req.call_args
            self.assertEqual(call[0][0], "POST")
            self.assertEqual(call[0][1], "pages")
            payload = call.kwargs["json"]
            self.assertEqual(payload["parent"], {"database_id": "digestdb"})
            self.assertEqual(
                payload["properties"]["タイトル"]["title"][0]["text"]["content"],
                "AIダイジェスト 2026-12-14",
            )
            self.assertEqual(payload["properties"]["日付"]["date"]["start"], "2026-12-14")
            self.assertFalse(payload["properties"]["既読"]["checkbox"])

    def test_updates_existing_row_without_touching_read_checkbox(self) -> None:
        client = NotionClient("token", "articledb")
        blocks = [{"type": "paragraph", "paragraph": {"rich_text": []}}]
        with (
            patch.object(client, "resolve_digest_row_page_id", return_value="existing-page"),
            patch.object(client, "_clear_block_children"),
            patch.object(client, "_append_block_children"),
            patch.object(client, "_request") as req,
        ):
            page_id = client.upsert_digest_in_database(
                digest_database_id="digestdb",
                title="AIダイジェスト 2026-12-14",
                date_iso="2026-12-14",
                blocks=blocks,
            )
            self.assertEqual(page_id, "existing-page")
            patch_props = req.call_args.kwargs["json"]["properties"]
            self.assertNotIn("既読", patch_props)


class TestResolveDigestRowPageId(unittest.TestCase):
    def test_picks_latest_edited_on_duplicates(self) -> None:
        client = NotionClient("token", "articledb")
        with patch.object(client, "_request") as req:
            req.side_effect = [
                {"results": [{"id": "old"}, {"id": "new"}], "has_more": False},
                {"last_edited_time": "2026-12-13T00:00:00.000Z"},
                {"last_edited_time": "2026-12-14T12:00:00.000Z"},
            ]
            with patch("builtins.print"):
                pid = client.resolve_digest_row_page_id(
                    "digestdb", title="AIダイジェスト 2026-12-14", date_iso="2026-12-14"
                )
            self.assertEqual(pid, "new")


if __name__ == "__main__":
    unittest.main()