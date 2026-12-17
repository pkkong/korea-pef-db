#!/usr/bin/env python3
"""Incremental restore reads only changed rows and still equals a full restore."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.newsletter.src import sync_newsletter_canonical_supabase as canonical  # noqa: E402

T0 = "2026-12-10T00:00:00+00:00"
T1 = "2026-12-11T00:00:00.123456+00:00"


def seed_remote(path: Path, documents: int = 30) -> None:
    """A stand-in for the Supabase canonical tables, kept as SQLite rows."""
    with sqlite3.connect(path) as conn:
        conn.executescript(canonical.DEFAULT_SCHEMA.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO news_source(source_code, source_name, source_kind, locator, is_active, created_at, updated_at) "
            "VALUES ('sample', 'Sample', 'rss', 'https://example.com/rss', 1, ?, ?)", (T0, T0))
        conn.execute("INSERT INTO news_run(run_id, run_date, started_at, status) VALUES ('run-1', '2026-12-10', ?, 'completed')", (T0,))
        for news_id in range(1, documents + 1):
            conn.execute(
                "INSERT INTO news_document(news_id, run_id, source_code, source_url, normalized_source_url, title, "
                "discovered_at, body_text, is_pe_relevant, raw_payload_json, updated_at) "
                "VALUES (?, 'run-1', 'sample', ?, ?, ?, '2026-12-10', ?, 1, '{\"k\": 1}', ?)",
                (news_id, f"https://example.com/{news_id}", f"https://example.com/{news_id}", f"기사 {news_id}",
                 "본문 " * 200, T0))
            conn.execute("INSERT INTO news_tag(tag_id, news_id, tag_type, tag_value, tag_source) VALUES (?, ?, 'section', 'GP', 'taxonomy')",
                         (news_id, news_id))
            conn.execute("INSERT INTO news_entity_link(link_id, news_id, entity_type, entity_ref, entity_name, link_source) "
                         "VALUES (?, ?, 'GP', 'gp-2', '엠비케이파트너스', 'matcher')", (news_id, news_id))


class FakeSupabase:
    """_read_all over the remote SQLite, honouring select and news_id=in.(...)."""

    def __init__(self, remote: Path):
        self.remote = remote
        self.document_body_rows = 0

    def read_all(self, resource: str, *, select: str | None = None, filters: dict[str, str] | None = None,
                 order: str | None = None) -> list[dict[str, object]]:
        spec = next(spec for spec in canonical.TABLES if spec.supabase_table == resource)
        with sqlite3.connect(self.remote) as conn:
            conn.row_factory = sqlite3.Row
            rows = canonical._sqlite_rows(conn, spec)
        if filters and "news_id" in filters:
            wanted = {int(value) for value in filters["news_id"].removeprefix("in.(").removesuffix(")").split(",")}
            rows = [row for row in rows if int(row["news_id"]) in wanted]
        if select:
            rows = [{column: row[column] for column in select.split(",")} for row in rows]
        elif spec is canonical.DOCUMENT_SPEC:
            self.document_body_rows += len(rows)
        return rows


def dump(path: Path) -> dict[str, object]:
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        tables = {spec.supabase_table: canonical._sqlite_rows(conn, spec) for spec in canonical.TABLES}
        tables["baseline"] = sorted(tuple(row) for row in conn.execute(f"SELECT * FROM {canonical.BASELINE_TABLE}"))
    return tables


class IncrementalRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.remote = self.root / "remote.sqlite"
        seed_remote(self.remote)
        self.fake = FakeSupabase(self.remote)
        self.patch = mock.patch.object(canonical, "_read_all", side_effect=self.fake.read_all)
        self.patch.start()
        # The sealed copy of the last run: a restore taken while Supabase held it.
        self.base = self.root / "base.sqlite"
        canonical.restore_canonical_db(self.base)
        self.fake.document_body_rows = 0

    def tearDown(self) -> None:
        self.patch.stop()
        self.directory.cleanup()

    def full_restore(self) -> dict[str, object]:
        path = self.root / "full.sqlite"
        canonical.restore_canonical_db(path)
        return dump(path)

    def test_unchanged_collection_reads_no_document_bodies_and_equals_a_full_restore(self) -> None:
        target = self.root / "out.sqlite"
        result = canonical.restore_canonical_db_from_baseline(target, self.base)
        self.assertEqual((result["mode"], result["refetched_documents"], result["documents"]), ("incremental", 0, 30))
        self.assertEqual(self.fake.document_body_rows, 0)
        self.assertEqual(dump(target), self.full_restore())
        self.assertTrue(all(not rows for rows in canonical.prepare_payload(target).values()))

    def test_new_updated_and_relinked_documents_are_the_only_bodies_read(self) -> None:
        with sqlite3.connect(self.remote) as conn:
            conn.execute("UPDATE news_document SET title = '수정', updated_at = ? WHERE news_id = 5", (T1,))
            conn.execute("DELETE FROM news_tag WHERE news_id = 5")
            conn.execute("INSERT INTO news_tag(tag_id, news_id, tag_type, tag_value, tag_source) VALUES (500, 5, 'section', 'LP', 'taxonomy')")
            conn.execute("UPDATE news_document SET raw_html_path = '', updated_at = ? WHERE news_id = 7", (T1,))
            conn.execute(
                "INSERT INTO news_document(news_id, run_id, source_code, source_url, normalized_source_url, title, discovered_at, updated_at) "
                "VALUES (31, 'run-1', 'sample', 'https://example.com/31', 'https://example.com/31', '신규', '2026-12-11', ?)", (T1,))
            conn.execute("INSERT INTO news_entity_link(link_id, news_id, entity_type, entity_ref, entity_name, link_source) "
                         "VALUES (31, 31, 'GP', 'gp-9', '아이엠엠프라이빗에쿼티', 'matcher')")
            conn.execute("INSERT INTO news_run(run_id, run_date, started_at, status) VALUES ('run-2', '2026-12-11', ?, 'completed')", (T1,))
        target = self.root / "out.sqlite"
        result = canonical.restore_canonical_db_from_baseline(target, self.base)
        self.assertEqual(result["refetched_documents"], 3)
        self.assertEqual(self.fake.document_body_rows, 3)
        self.assertEqual(dump(target), self.full_restore())

    def test_same_timestamp_spelled_differently_is_not_a_change(self) -> None:
        with sqlite3.connect(self.base) as conn:
            conn.execute("UPDATE news_document SET updated_at = '2026-12-10T00:00:00Z'")
        result = canonical.restore_canonical_db_from_baseline(self.root / "out.sqlite", self.base)
        self.assertEqual(result["refetched_documents"], 0)

    def test_document_removed_remotely_falls_back_to_a_full_restore(self) -> None:
        with sqlite3.connect(self.remote) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("DELETE FROM news_document WHERE news_id = 3")
        target = self.root / "out.sqlite"
        with self.assertRaises(canonical.IncrementalRestoreMismatch):
            canonical.restore_canonical_db_from_baseline(target, self.base)
        self.assertFalse(target.exists())
        result = canonical.restore_canonical_db_preferring_baseline(target, self.base)
        self.assertEqual(result["mode"], "full")
        self.assertEqual(dump(target), self.full_restore())

    def test_missing_corrupt_or_unsynced_copy_falls_back_to_a_full_restore(self) -> None:
        garbage = self.root / "garbage.sqlite"
        garbage.write_bytes(b"not a database")
        no_baseline = self.root / "no_baseline.sqlite"
        seed_remote(no_baseline)
        old_version = self.root / "old_version.sqlite"
        canonical.restore_canonical_db(old_version)
        with sqlite3.connect(old_version) as conn:
            conn.execute(f"UPDATE {canonical.BASELINE_TABLE} SET digest = '1' WHERE table_name = 'version'")
        (self.root / "full.sqlite").unlink(missing_ok=True)
        for candidate in (self.root / "missing.sqlite", garbage, no_baseline, old_version):
            with self.subTest(candidate=candidate.name):
                target = self.root / f"out-{candidate.name}"
                result = canonical.restore_canonical_db_preferring_baseline(target, candidate)
                self.assertEqual(result["mode"], "full")
                self.assertEqual(dump(target), self.full_restore())
                (self.root / "full.sqlite").unlink()

    def test_restricted_supabase_is_not_turned_into_a_full_read(self) -> None:
        self.patch.stop()
        with mock.patch.object(canonical, "_read_all", side_effect=canonical.SupabaseRestrictedError("HTTP 402")) as read:
            with self.assertRaises(canonical.SupabaseRestrictedError):
                canonical.restore_canonical_db_preferring_baseline(self.root / "out.sqlite", self.base)
        self.assertEqual(read.call_count, 1)
        self.patch.start()

    def test_cli_uses_the_baseline_and_reports_the_mode(self) -> None:
        target = self.root / "cli.sqlite"
        with mock.patch("builtins.print") as printed:
            code = canonical.main(["--restore", "--db", str(target), "--baseline-db", str(self.base)])
        self.assertEqual(code, 0)
        self.assertIn('"mode": "incremental"', " ".join(str(call.args[0]) for call in printed.call_args_list))


if __name__ == "__main__":
    unittest.main()
