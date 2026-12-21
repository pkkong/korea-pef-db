"""Brief archive repair: add GP profile links only, from public data."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.newsletter.src import enrich_archive_profile_links as enrich  # noqa: E402
from services.newsletter.src.newsletter_site_support import read_embedded_archive  # noqa: E402

GP = "https://kpef-gp.vercel.app"
GPS = (
    '<article class="gp-card" data-url="gp-2.html" data-profile="detail" data-active="1" data-name="엠비케이파트너스"></article>'
    '<article class="gp-card" data-url="gp-56.html" data-profile="detail" data-active="1" data-name="한앤컴퍼니"></article>'
)


def article(i: int, title: str, gp_names: list[str], **extra) -> dict:
    return {"id": f"clip-1-{i}", "rank": i, "title": title, "url": f"https://news.example/{i}",
            "summaryText": "", "gpNames": gp_names, "lpNames": [], "gpProfileLinks": [], "lpProfileLinks": [], **extra}


ARCHIVE = [
    {"reportDate": "2026-12-11", "articleCount": 3, "articles": [
        article(0, "MBK파트너스, 새 펀드 결성", ["엠비케이파트너스"]),
        article(1, "한앤컴퍼니 회수", []),  # name not already shown: no link added
        article(2, "무관한 기사", []),
    ]},
    {"reportDate": "2026-12-10", "articleCount": 1, "articles": [
        article(0, "한앤컴퍼니, 4조 회수", ["한앤컴퍼니"],
                gpProfileLinks=[{"id": "56", "name": "한앤컴퍼니", "url": f"{GP}/gp-56.html"}]),
    ]},
]


def site(archive: list[dict]) -> Path:
    root = Path(tempfile.mkdtemp())
    (root / "archive.json").write_text(json.dumps(archive, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    payload = json.dumps(archive, ensure_ascii=False).replace("</", "<\\/")
    for name in enrich.ARCHIVE_HTML_FILES:
        (root / name).write_text(f"<html><script>window.KPEF_DAILY_ARCHIVE = {payload};</script></html>", encoding="utf-8")
    (root / "gps.html").write_text("other service file", encoding="utf-8")
    return root


class EnrichTests(unittest.TestCase):
    def test_only_links_for_names_already_shown(self) -> None:
        enriched, counts = enrich.enrich(copy.deepcopy(ARCHIVE), GPS, GP)
        first = enriched[0]["articles"]
        self.assertEqual(first[0]["gpProfileLinks"], [{"id": "2", "name": "엠비케이파트너스", "url": f"{GP}/gp-2.html"}])
        self.assertEqual(first[1]["gpProfileLinks"], [])
        self.assertEqual(first[1]["gpNames"], [])
        self.assertEqual(counts["gp_links"], 1)
        self.assertEqual(counts["gp_kept_existing"], 1)
        self.assertEqual(enriched[1], ARCHIVE[1])

    def test_any_other_change_is_refused(self) -> None:
        after = copy.deepcopy(ARCHIVE)
        after[0]["articles"][0]["gpProfileLinks"] = [{"id": "2", "name": "x", "url": f"{GP}/gp-2.html"}]
        enrich.check_only_links_added(ARCHIVE, after)
        after[0]["articles"][0]["title"] = "changed"
        with self.assertRaises(enrich.EnrichmentError):
            enrich.check_only_links_added(ARCHIVE, after)
        replaced = copy.deepcopy(ARCHIVE)
        replaced[1]["articles"][0]["gpProfileLinks"] = []
        with self.assertRaises(enrich.EnrichmentError):
            enrich.check_only_links_added(ARCHIVE, replaced)

    def test_write_keeps_embedded_archives_equal_and_other_files(self) -> None:
        root = site(ARCHIVE)
        archive = enrich.check_mirror(root)
        enriched, _ = enrich.enrich(archive, GPS, GP)
        enrich.write_site(root, enriched)
        self.assertEqual(enrich.check_mirror(root), enriched)
        for name in enrich.ARCHIVE_HTML_FILES:
            self.assertEqual(read_embedded_archive(root / name), enriched)
        self.assertEqual((root / "gps.html").read_text(encoding="utf-8"), "other service file")

    def test_mismatched_mirror_stops_before_writing(self) -> None:
        root = site(ARCHIVE)
        (root / "index.html").write_text("<html></html>", encoding="utf-8")
        with self.assertRaises(enrich.EnrichmentError):
            enrich.check_mirror(root)

    def test_unavailable_gp_directory_stops(self) -> None:
        with self.assertRaises(enrich.EnrichmentError):
            enrich.enrich(copy.deepcopy(ARCHIVE), "", GP)


if __name__ == "__main__":
    unittest.main()
