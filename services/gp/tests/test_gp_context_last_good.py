"""E-5: GP builds keep the previous good LP and brief context when a read fails."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.gp.src import gp_context_last_good  # noqa: E402
from services.gp.src import hydrate_gp_lp_context as lp_context  # noqa: E402
from services.gp.src import hydrate_gp_news_context as news_context  # noqa: E402

LP_PAYLOAD = {
    "schemaVersion": "lp-public-notice-context-v1",
    "reportDate": "2026-12-07",
    "notices": [{
        "noticeId": "17", "lpCode": "nps", "lpName": "국민연금기금", "title": "2026년 PEF 출자사업",
        "eventType": "final_selection", "eventDate": "2026-08-28", "selectedGpNames": ["MBK"],
        "noticeUrl": "https://example.test/notices/17",
    }],
}
ARCHIVE = [{"reportDate": "2026-12-07", "articles": [
    {"title": "MBK파트너스, 신규 펀드 결성", "url": "https://news.example/a1", "section": "Market", "gpNames": ["MBK"]},
]}]


def create_gp_db(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE gp_house (gp_id INTEGER PRIMARY KEY, gp_name TEXT NOT NULL, gp_name_norm TEXT NOT NULL)")
        conn.execute("""CREATE TABLE gp_profile (source_gp_id INTEGER PRIMARY KEY, standard_gp_name TEXT NOT NULL,
            display_name_ko TEXT, legal_entity_name_ko TEXT, legal_entity_name_en TEXT, alias_names TEXT, raw_name_variants TEXT)""")
        conn.execute("INSERT INTO gp_house VALUES (2, '엠비케이파트너스', '엠비케이파트너스')")
        conn.execute("INSERT INTO gp_profile VALUES (2, '엠비케이파트너스', '엠비케이파트너스', '', '', 'MBK', '')")


def run(module, argv):
    with patch("sys.stdout", new_callable=io.StringIO) as stdout, patch("sys.stderr", new_callable=io.StringIO) as stderr:
        code = module.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


def counts(db: Path) -> tuple[int, int]:
    with sqlite3.connect(db) as conn:
        notices = conn.execute("SELECT COUNT(*) FROM lp_commitment_notice").fetchone()[0] if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='lp_commitment_notice'").fetchone() else 0
        links = conn.execute("SELECT COUNT(*) FROM news_entity_link").fetchone()[0] if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='news_entity_link'").fetchone() else 0
    return notices, links


class GPContextLastGoodTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.db = root / "gp.db"
        create_gp_db(self.db)
        self.lp_copy = root / "context" / "lp-context.json"
        self.news_copy = root / "context" / "news-context.json"
        self.env = patch.dict(os.environ, {"SUPABASE_URL": "https://db.example", "SUPABASE_PUBLISHABLE_KEY": "k"})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.directory.cleanup()

    def test_lp_context_saved_after_success_and_reused_after_failure(self) -> None:
        with patch.object(lp_context, "fetch_context_rpc", return_value=LP_PAYLOAD):
            code, out, _ = run(lp_context, ["--db", str(self.db), "--last-good", str(self.lp_copy)])
        self.assertEqual(code, 0)
        self.assertIn('"context_source": "live"', out)
        saved = self.lp_copy.read_bytes()
        fresh_db = Path(self.directory.name) / "fresh.db"
        create_gp_db(fresh_db)
        with patch.object(lp_context, "fetch_context_rpc", side_effect=OSError("HTTP 402")), \
                patch.object(lp_context.time, "sleep"):
            code, out, err = run(lp_context, ["--db", str(fresh_db), "--last-good", str(self.lp_copy)])
        self.assertEqual(code, 0)
        self.assertIn('"context_source": "last_good"', out)
        self.assertIn("::warning::", err)
        self.assertEqual(counts(fresh_db)[0], 1)
        self.assertEqual(self.lp_copy.read_bytes(), saved)

    def test_empty_lp_context_does_not_overwrite_previous_good(self) -> None:
        with patch.object(lp_context, "fetch_context_rpc", return_value=LP_PAYLOAD):
            run(lp_context, ["--db", str(self.db), "--last-good", str(self.lp_copy)])
        saved = self.lp_copy.read_bytes()
        empty = {**LP_PAYLOAD, "notices": []}
        with patch.object(lp_context, "fetch_context_rpc", return_value=empty):
            code, out, _ = run(lp_context, ["--db", str(self.db), "--last-good", str(self.lp_copy)])
        self.assertEqual(code, 0)
        self.assertIn('"context_source": "last_good"', out)
        self.assertEqual(self.lp_copy.read_bytes(), saved)
        self.assertEqual(counts(self.db)[0], 1)

    def test_lp_failure_without_previous_good_still_fails(self) -> None:
        with patch.object(lp_context, "fetch_context_rpc", side_effect=OSError("HTTP 402")), \
                patch.object(lp_context.time, "sleep"):
            code, _, err = run(lp_context, ["--db", str(self.db), "--last-good", str(self.lp_copy)])
        self.assertEqual(code, 1)
        self.assertIn("FAIL GP LP context", err)
        self.assertFalse(self.lp_copy.exists())

    def test_tampered_previous_good_is_rejected(self) -> None:
        with patch.object(lp_context, "fetch_context_rpc", return_value=LP_PAYLOAD):
            run(lp_context, ["--db", str(self.db), "--last-good", str(self.lp_copy)])
        record = json.loads(self.lp_copy.read_text())
        record["payload"]["notices"][0]["selectedGpNames"] = ["다른 운용사"]
        self.lp_copy.write_text(json.dumps(record))
        with patch.object(lp_context, "fetch_context_rpc", side_effect=OSError("down")), patch.object(lp_context.time, "sleep"):
            code, _, err = run(lp_context, ["--db", str(self.db), "--last-good", str(self.lp_copy)])
        self.assertEqual(code, 1)
        self.assertIn("hash mismatch", err)

    def test_news_archive_saved_and_reused(self) -> None:
        with patch.object(news_context, "fetch_archive", return_value=ARCHIVE):
            code, out, _ = run(news_context, ["--db", str(self.db), "--last-good", str(self.news_copy)])
        self.assertEqual(code, 0)
        self.assertIn('"context_source": "live"', out)
        fresh_db = Path(self.directory.name) / "fresh.db"
        create_gp_db(fresh_db)
        for failure in (OSError("down"), None):
            fetch = patch.object(news_context, "fetch_archive", side_effect=failure) if failure else \
                patch.object(news_context, "fetch_archive", return_value=[])
            with self.subTest(failure=failure), fetch, patch.object(news_context.time, "sleep"):
                code, out, err = run(news_context, ["--db", str(fresh_db), "--last-good", str(self.news_copy)])
                self.assertEqual(code, 0, err)
                self.assertIn('"context_source": "last_good"', out)
                self.assertGreaterEqual(counts(fresh_db)[1], 1)
        record = json.loads(self.news_copy.read_text())
        self.assertEqual(record["item_count"], 1)

    def test_without_flag_behaviour_is_unchanged(self) -> None:
        with patch.object(lp_context, "fetch_context_rpc", return_value={**LP_PAYLOAD, "notices": []}):
            code, out, _ = run(lp_context, ["--db", str(self.db)])
        self.assertEqual(code, 0)
        self.assertIn('"context_source": "live"', out)

    def test_empty_payload_is_never_saved(self) -> None:
        with self.assertRaises(gp_context_last_good.GPContextLastGoodError):
            gp_context_last_good.save(self.lp_copy, "lp_context", {"notices": []}, item_count=0)
        self.assertFalse(self.lp_copy.exists())


if __name__ == "__main__":
    unittest.main()
