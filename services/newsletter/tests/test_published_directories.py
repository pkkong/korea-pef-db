"""Brief tags from verified copies when the GP/LP sites and Supabase are down,
and GP/LP links moved to new addresses only when GP_PUBLIC_URL/LP_PUBLIC_URL say so."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.newsletter.src import newsletter_entity_tags as tags  # noqa: E402
from services.newsletter.src import pin_public_directories as pin  # noqa: E402
from services.newsletter.web import newsletter_ui as ui  # noqa: E402


class Response:
    def __init__(self, body: str, headers: dict[str, str] | None = None):
        self.body, self.headers = body.encode("utf-8"), headers or {}

    def read(self) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def gp_page(cards: int = 712) -> str:
    return "".join([
        '<article class="gp-card" data-url="gp-2.html" data-name="엠비케이파트너스" data-active="1"></article>',
        *(f'<article class="gp-card" data-name="시험운용사{i:04d}" data-active="0"></article>' for i in range(1, cards)),
    ])


def lp_page(rows: int = 22) -> str:
    names = [("nps", "국민연금기금"), *((f"lp{i:02d}", f"시험기관{i:02d}") for i in range(1, rows))]
    return "<table>" + "".join(
        f'<tr><td class="inst-name"><a href="institution-{code}.html"><b>{name}</b></a></td></tr>'
        for code, name in names) + "</table>"


def routed(pages: dict[str, Response]):
    """urlopen that answers by the request's path suffix; anything else is a 404."""
    def opener(request, timeout=30):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        for suffix, response in pages.items():
            if url.endswith(suffix):
                return response
        raise OSError(f"404 {url}")
    return opener


def export(service: str, pages: dict[str, str], **fields) -> dict:
    return {"schema": f"kpef-{service}-last-good-v1", "service": service, **fields,
            "pages": {name: {"html": html, "sha256": hashlib.sha256(html.encode()).hexdigest()}
                      for name, html in pages.items()}}


class PinnedDirectoryFileTests(unittest.TestCase):
    def test_the_committed_pin_is_a_full_verified_publication(self):
        data = tags.pinned_directories()
        self.assertTrue(data["gp"]["snapshot_id"].startswith("fss-"))
        self.assertGreaterEqual(len(data["gp"]["cards"]), tags.GP_DIRECTORY_MIN_CARDS)
        self.assertTrue(data["lp"]["run_id"])
        self.assertGreaterEqual(len(data["lp"]["institutions"]), tags.LP_DIRECTORY_MIN_ROWS)
        entries = tags.parse_gp_directory(tags.pinned_gp_directory_html())
        self.assertEqual(len(entries), len(data["gp"]["cards"]))
        self.assertIn(("gp:2", "엠비케이파트너스", True, True), entries)
        self.assertEqual(pin.render_pin(data), tags.PINNED_DIRECTORIES.read_text(encoding="utf-8"))

    def test_pin_builder_checks_every_page_it_uses(self):
        gp = export("gp", {"gps.html": gp_page(), "gp-2.html": "<p>MBK</p>"}, snapshot_id="fss-x")
        lp_pages = {"institution-directory.html": lp_page(),
                    **{f"institution-{c}.html": "<p></p>" for c in ["nps", *(f"lp{i:02d}" for i in range(1, 22))]}}
        lp = export("lp", lp_pages, run_id="run-x")
        made = {"schema": tags.PINNED_DIRECTORIES_SCHEMA, "gp": pin.gp_pin(gp), "lp": pin.lp_pin(lp)}
        self.assertEqual(made["gp"]["cards"][0], ["엠비케이파트너스", "2", 1])
        self.assertEqual(json.loads(pin.render_pin(made)), made)

        tampered = json.loads(json.dumps(gp))
        tampered["pages"]["gps.html"]["html"] += "<!-- edited -->"
        no_profile = export("gp", {"gps.html": gp_page()}, snapshot_id="fss-x")
        no_snapshot = export("gp", {"gps.html": gp_page(), "gp-2.html": ""})
        short = export("gp", {"gps.html": gp_page(300), "gp-2.html": ""}, snapshot_id="fss-x")
        for bad in (tampered, no_profile, no_snapshot, short):
            with self.subTest(bad=bad.get("snapshot_id")), self.assertRaises(ValueError):
                pin.gp_pin(bad)
        missing_page = export("lp", {"institution-directory.html": lp_page()}, run_id="run-x")
        with self.assertRaises(ValueError):
            pin.lp_pin(missing_page)

    def test_pin_command_writes_nothing_when_a_check_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            gp_path, lp_path, out = Path(tmp, "gp.json.gz"), Path(tmp, "lp.json"), Path(tmp, "pin.json")
            with gzip.open(gp_path, "wt", encoding="utf-8") as handle:
                json.dump(export("gp", {"gps.html": gp_page(300)}, snapshot_id="fss-x"), handle)
            lp_path.write_text(json.dumps(export("lp", {}, run_id="r")), encoding="utf-8")
            with mock.patch("sys.stderr"):
                self.assertEqual(pin.main(["--gp", str(gp_path), "--lp", str(lp_path), "--out", str(out)]), 1)
            self.assertFalse(out.exists())


class VerifiedCopyFallbackTests(unittest.TestCase):
    def test_static_gp_site_is_accepted_by_the_snapshot_in_its_health(self):
        opener = routed({"/gps.html": Response(gp_page()), "/health.json": Response('{"status": "ok", "service": "gp", "runtime": "static", "snapshot_id": "fss-x", '
                                              '"reporting_period": "2025Q4", "published_at": "2026-11-13T07:26:28+00:00"}')})
        with mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
             mock.patch.object(tags, "pinned_gp_directory_html", side_effect=AssertionError("pin not needed")), \
             mock.patch.object(tags, "urlopen", side_effect=opener):
            self.assertEqual(tags.fetch_gp_directory_html(), gp_page())

    def test_a_copy_inside_another_service_falls_through_to_the_pin(self):
        # pkkong.github.io/kpef-newsletter/gps.html: full page, but the health is the Brief's own.
        opener = routed({"/gps.html": Response(gp_page()),
                         "/health.json": Response('{"service": "kpef-newsletter", "report_date": "2026-12-22"}')})
        with mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
             mock.patch.object(tags, "urlopen", side_effect=opener), mock.patch("builtins.print") as printed:
            html = tags.fetch_gp_directory_html()
        self.assertEqual(html, tags.pinned_gp_directory_html())
        self.assertIn("pinned directory fss-", printed.call_args[0][0])

    def test_static_lp_site_is_accepted_by_the_run_in_its_health(self):
        opener = routed({"/institution-directory.html": Response(lp_page()), "/health.json": Response('{"status": "ok", "service": "lp", "runtime": "static", '
                                                                   '"run_id": "r", "published_at": "2026-12-21T06:17:31+00:00"}')})
        with mock.patch.object(tags, "fetch_lp_public_context", side_effect=OSError("HTTP 402")), \
             mock.patch.object(tags, "pinned_lp_directory", side_effect=AssertionError("pin not needed")), \
             mock.patch.object(tags, "urlopen", side_effect=opener):
            payload = tags.fetch_lp_link_context()
        self.assertEqual(len(payload["institutions"]), 22)

    def test_everything_down_tags_from_the_pin_and_links_only_published_pages(self):
        down = mock.patch.object(tags, "urlopen", side_effect=OSError("HTTP 402"))
        with down, mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
                mock.patch.object(tags, "fetch_lp_public_context", side_effect=OSError("HTTP 402")), \
                mock.patch("builtins.print"):
            catalog = tags.load_catalog()
        self.assertTrue(catalog.available("GP"))
        self.assertTrue(catalog.available("LP_LINKS"))
        self.assertEqual(catalog.status["LP_PROGRAMS"], "unavailable:public_directory")
        program = [{"id": "p1", "code": "nps", "name": "기존 사업", "stage": "선정 결과", "url": "https://x/p1"}]
        entry = [{"reportDate": "2026-12-22", "articles": [
            {"url": "https://news.example/1", "summaryLines": [], "programLinks": program,
             "title": "엠비케이파트너스, 국민연금 출자 펀드로 경찰공제회와 공동 투자"},
            {"url": "https://news.example/2", "summaryLines": [],
             "title": "아이엠엠인베스트먼트, 사모펀드로 지분 인수"}]}]
        tagged, _ = tags.tag_archive_entries(entry, catalog, entry)
        first, second = tagged[0]["articles"]
        self.assertEqual(first["gpNames"], ["엠비케이파트너스"])
        self.assertEqual([link["url"].rsplit("/", 1)[1] for link in first["gpProfileLinks"]], ["gp-2.html"])
        self.assertEqual({link["code"] for link in first["lpProfileLinks"]}, {"nps", "pmaa"})
        self.assertEqual(first["programLinks"], program)  # no program data in the pin: kept, never added
        self.assertEqual(second["gpNames"], ["아이엠엠인베스트먼트"])
        self.assertTrue(second["gpProfileLinks"])  # gp-41 is a published profile in the pinned snapshot

    def test_a_broken_pin_keeps_the_original_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp, "pin.json")
            broken.write_text('{"schema": "other"}', encoding="utf-8")
            with mock.patch.object(tags, "PINNED_DIRECTORIES", broken), \
                 mock.patch.object(tags, "_fetch_gp_directory_rest", side_effect=OSError("HTTP 402")), \
                 mock.patch.object(tags, "fetch_lp_public_context", side_effect=OSError("HTTP 402")), \
                 mock.patch.object(tags, "urlopen", side_effect=OSError("HTTP 402")):
                with self.assertRaisesRegex(OSError, "402"):
                    tags.fetch_gp_directory_html()
                with self.assertRaisesRegex(OSError, "402"):
                    tags.fetch_lp_link_context()


class SticAliasTests(unittest.TestCase):
    """스틱크레딧 is STIC Investments' credit division; its sister companies keep their own names."""

    @classmethod
    def setUpClass(cls):
        cls.catalog = tags.load_catalog(fetch_gp_html=tags.pinned_gp_directory_html,
                                        fetch_lp_context=tags.pinned_lp_directory)

    def tag(self, title: str, summary: str = "") -> dict:
        return tags.tag_text(title, summary, self.catalog, "2026-12-22")

    def test_stic_credit_links_to_stic_investments(self):
        found = self.tag("스틱크레딧, '국내 베이컨 1위' 에쓰푸드에 700억 투자",
                         "스틱크레딧 부문 블라인드펀드 소진율 60% 넘어")
        self.assertEqual(found["gpNames"], ["스틱인베스트먼트"])
        self.assertEqual([link["id"] for link in found["gpProfileLinks"]], ["22"])

    def test_sister_companies_are_not_stic_investments(self):
        for name in ("스틱벤처스", "스틱얼터너티브자산운용"):
            with self.subTest(name=name):
                found = self.tag(f"{name}, 사모펀드 신규 결성", f"{name}가 블라인드펀드를 결성했다")
                self.assertEqual(found["gpNames"], [name])
                self.assertEqual(found["gpProfileLinks"], [])  # no published profile of their own

    def test_kyobo_securities_stays_untagged(self):
        found = self.tag("교보證, 기관용 사모펀드 진출…내년 1000억 규모",
                         "교보증권은 최근 기관전용 사모펀드 업무집행사원 등록을 마쳤다")
        self.assertEqual(found["gpNames"], [])

ARCHIVE = [{"reportDate": "2026-12-22", "articles": [{
    "title": "기사", "url": "https://news.example/1",
    "gpProfileLinks": [{"id": "2", "name": "엠비케이파트너스", "url": "https://kpef-gp.vercel.app/gp-2.html"}],
    "lpProfileLinks": [{"code": "nps", "name": "국민연금기금", "url": "https://kpef-lp.vercel.app/institution-nps.html"},
                       {"code": "x", "name": "다른 곳", "url": "https://elsewhere.example/institution-x.html"}],
    "programLinks": [{"id": "p", "code": "nps", "name": "사업", "stage": "모집 공고",
                      "url": "https://kpef-lp.vercel.app/program-p.html"}]}]}]


class SiblingAddressTests(unittest.TestCase):
    def render(self, env: dict[str, str]) -> str:
        clean = {k: v for k, v in os.environ.items() if k not in {"GP_PUBLIC_URL", "LP_PUBLIC_URL"}}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
            return ui.render_app("2026-12-22", ARCHIVE[0]["articles"], "", {}, ARCHIVE, [], newsletter_only=True)

    def test_without_settings_links_and_buttons_stay_as_published(self):
        with mock.patch.dict(os.environ, {"GP_PUBLIC_URL": "", "LP_PUBLIC_URL": ""}):
            self.assertIs(ui.rebase_sibling_links(ARCHIVE), ARCHIVE)
            # Workflow variables that are not set arrive as empty strings: same addresses as before.
            self.assertEqual(tags.gp_public_url(), "https://kpef-gp.vercel.app")
            self.assertEqual(tags.lp_public_url(), "https://kpef-lp.vercel.app")
        html = self.render({})
        self.assertIn('href="https://kpef-lp.vercel.app/"', html)
        self.assertIn('href="https://kpef-gp.vercel.app/gps.html"', html)
        self.assertIn("https://kpef-gp.vercel.app/gp-2.html", html)

    def test_new_addresses_apply_to_old_links_and_buttons_only_on_the_page(self):
        before = json.dumps(ARCHIVE, ensure_ascii=False)
        html = self.render({"GP_PUBLIC_URL": "https://gp.example.org/", "LP_PUBLIC_URL": "https://lp.example.org/kpef"})
        self.assertNotIn("kpef-gp.vercel.app", html)
        self.assertNotIn("kpef-lp.vercel.app", html)
        self.assertIn("https://gp.example.org/gp-2.html", html)
        self.assertIn("https://lp.example.org/kpef/institution-nps.html", html)
        self.assertIn("https://lp.example.org/kpef/program-p.html", html)
        self.assertIn("https://elsewhere.example/institution-x.html", html)  # other hosts untouched
        self.assertIn('href="https://lp.example.org/kpef/"', html)
        self.assertIn('href="https://gp.example.org/gps.html"', html)
        self.assertEqual(json.dumps(ARCHIVE, ensure_ascii=False), before)  # stored archive not modified

    def test_only_the_configured_service_moves(self):
        html = self.render({"GP_PUBLIC_URL": "https://gp.example.org"})
        self.assertIn("https://gp.example.org/gp-2.html", html)
        self.assertIn("https://kpef-lp.vercel.app/institution-nps.html", html)
        self.assertIn('href="https://kpef-lp.vercel.app/"', html)


if __name__ == "__main__":
    unittest.main()
