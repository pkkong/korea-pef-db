"""Brief GP tags keep working while the REST read of the GP snapshot fails."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.newsletter.src import newsletter_entity_tags as tags  # noqa: E402

MBK_CARD = '<article class="gp-card" data-url="gp-2.html" data-name="엠비케이파트너스"></article>'


def directory(cards: int) -> str:
    """A gps.html with ``cards`` cards; the first is MBK when there is any."""
    filler = (f'<article class="gp-card" data-url="gp-{9000 + i}.html" data-name="시험운용사{i:04d}"></article>'
              for i in range(1, cards))
    return "".join([MBK_CARD, *filler]) if cards else "<main></main>"


PAGE = directory(712)  # the published 2025Q4 snapshot size

# Tests below that expect "no verified copy" also switch off the pinned list.
NO_PIN = mock.patch.object(tags, "pinned_gp_directory_html", side_effect=LookupError("no_pin"))


class Response:
    def __init__(self, body: str, headers: dict[str, str]):
        self.body, self.headers = body.encode("utf-8"), headers

    def read(self) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class GpDirectoryFallbackTests(unittest.TestCase):
    def test_public_snapshot_page_is_used_when_rest_fails(self) -> None:
        with mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
             mock.patch.object(tags, "urlopen", return_value=Response(PAGE, {"X-GP-Snapshot-Id": "fss-x"})) as opened:
            self.assertEqual(tags.fetch_gp_directory_html(), PAGE)
        self.assertTrue(opened.call_args[0][0].full_url.endswith("/gps.html"))

    def test_a_page_that_is_not_a_published_snapshot_keeps_the_rest_error(self) -> None:
        with NO_PIN, mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
             mock.patch.object(tags, "urlopen", return_value=Response(PAGE, {})):
            with self.assertRaisesRegex(OSError, "402"):
                tags.fetch_gp_directory_html()

    def test_rest_result_is_preferred(self) -> None:
        rest_page = directory(712) + "<!-- rest -->"
        with mock.patch.object(tags, "_fetch_gp_directory_rest", return_value=rest_page), \
             mock.patch.object(tags, "urlopen") as opened:
            self.assertEqual(tags.fetch_gp_directory_html(), rest_page)
        opened.assert_not_called()

    def test_builds_without_credentials_stay_offline(self) -> None:
        env = {"SUPABASE_URL": "", "SUPABASE_PUBLISHABLE_KEY": "", "SUPABASE_ANON_KEY": ""}
        with mock.patch.dict(tags.os.environ, env), mock.patch.object(tags, "urlopen") as opened:
            with self.assertRaisesRegex(LookupError, "no_credentials"):
                tags.fetch_gp_directory_html()
            catalog = tags.load_catalog(fetch_lp_context=lambda: (_ for _ in ()).throw(LookupError("no_credentials")))
        opened.assert_not_called()
        self.assertEqual(catalog.status["GP"], "unavailable:no_credentials")

    def test_rest_402_still_tags_gp_from_the_public_snapshot(self) -> None:
        with mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
             mock.patch.object(tags, "urlopen", return_value=Response(PAGE, {"X-GP-Snapshot-Id": "fss-x"})):
            catalog = tags.load_catalog(fetch_lp_context=lambda: (_ for _ in ()).throw(OSError("HTTP 402")))
        self.assertTrue(catalog.available("GP"))
        entry = {"reportDate": "2026-12-12", "articles": [
            {"url": "https://news.example/1", "title": "엠비케이파트너스, 사모펀드로 지분 인수", "summaryLines": []}]}
        tagged, report = tags.tag_archive_entries([entry], catalog)
        article = tagged[0]["articles"][0]
        self.assertEqual(article["gpNames"], ["엠비케이파트너스"])
        self.assertTrue(article["gpProfileLinks"][0]["url"].endswith("/gp-2.html"))
        self.assertTrue(report["status"]["LP_LINKS"].startswith("unavailable"))

    def test_full_short_and_empty_directories(self) -> None:
        for cards, usable in ((712, True), (300, False), (0, False)):
            with self.subTest(cards=cards):
                page = directory(cards)
                with NO_PIN, mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
                     mock.patch.object(tags, "urlopen", return_value=Response(page, {"X-GP-Snapshot-Id": "fss-x"})):
                    catalog = tags.load_catalog(fetch_lp_context=lambda: {})
                self.assertEqual(catalog.available("GP"), usable)
                if not usable:  # REST failed and the public page is too short
                    self.assertEqual(catalog.status["GP"], "unavailable:OSError")

    def test_short_rest_directory_falls_back_to_the_full_public_page(self) -> None:
        with mock.patch.object(tags, "_fetch_gp_directory_rest", return_value=directory(300)), \
             mock.patch.object(tags, "urlopen", return_value=Response(PAGE, {"X-GP-Snapshot-Id": "fss-x"})):
            self.assertEqual(tags.fetch_gp_directory_html(), PAGE)

    def test_short_rest_and_short_public_keep_previous_tags(self) -> None:
        with NO_PIN, mock.patch.object(tags, "_fetch_gp_directory_rest", return_value=directory(300)), \
             mock.patch.object(tags, "urlopen", return_value=Response(directory(0), {"X-GP-Snapshot-Id": "fss-x"})):
            catalog = tags.load_catalog(fetch_lp_context=lambda: {})
        self.assertEqual(catalog.status["GP"], "unavailable:rest_gp_directory_too_small:300")
        previous = [{"reportDate": "2026-12-04", "articles": [{
            "url": "https://news.example/1", "title": "엠비케이파트너스, 지분 인수", "summaryLines": [],
            "gpNames": ["엠비케이파트너스"],
            "gpProfileLinks": [{"id": "2", "name": "엠비케이파트너스", "url": "https://kpef-gp.vercel.app/gp-2.html"}]}]}]
        tagged, _ = tags.tag_archive_entries(previous, catalog, previous)
        self.assertEqual(tagged[0]["articles"][0]["gpProfileLinks"], previous[0]["articles"][0]["gpProfileLinks"])
        self.assertEqual(tagged[0]["articles"][0]["gpNames"], ["엠비케이파트너스"])


if __name__ == "__main__":
    unittest.main()
