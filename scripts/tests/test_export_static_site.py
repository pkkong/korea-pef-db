import gzip
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from scripts import export_static_site as static

ADDRESSES = {"NEWSLETTER_PUBLIC_URL": "https://brief.example", "LP_PUBLIC_URL": "https://lp.example",
             "GP_PUBLIC_URL": "https://gp.example"}


def issue(date="2026-12-21", articles=1):
    return {"reportDate": date, "visibleDate": date.replace("-", "."), "articleCount": articles, "articles": [{
        "id": f"a{n}", "rank": n, "section": "GP", "title": "기사", "url": f"https://news.example/{n}", "source": "신문",
        "gpNames": ["가나"], "gpProfileLinks": [{"id": "2", "name": "가나", "url": "https://kpef-gp.vercel.app/gp-2.html"}]}
        for n in range(articles)]}


def brief_export(folder, archive, env=ADDRESSES, **options):
    path = Path(folder, "archive.json")
    path.write_text(json.dumps(archive, ensure_ascii=False), encoding="utf-8")
    with patch.dict(os.environ, env):
        return static.export("newsletter", Path(folder, "site"), path, **options)


def answer(status, body=None):
    return lambda _url: (status, json.dumps(body).encode() if body is not None else b"")


class StaticExportTests(unittest.TestCase):
    def test_brief_becomes_files_that_point_to_the_configured_services(self):
        with tempfile.TemporaryDirectory() as folder:
            result = brief_export(folder, [issue()])
            out = Path(folder, "site")
            page = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("https://gp.example/gp-2.html", page)
            self.assertNotIn("vercel.app", page + (out / "archive.json").read_text(encoding="utf-8"))
            self.assertTrue((out / "404.html").is_file())
            self.assertEqual(("2026-12-21", 1, 1), (result["report_date"], result["issue_count"], result["article_count"]))

    def test_a_link_without_a_page_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "index.html").write_text('<a href="gone.html?x=1">a</a><a href="/index.html">b</a><i data-src="2025Q4"></i>', encoding="utf-8")
            self.assertEqual({"gone.html": "index.html"}, static.missing_links(Path(folder)))

    def test_lp_and_gp_stop_without_a_verified_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            absent = str(Path(folder, "none.json.gz"))
            with patch.dict(os.environ, {"LP_LAST_GOOD_PATH": absent, "GP_LAST_GOOD_PATH": absent}):
                for service in ("lp", "gp"):
                    with self.assertRaises(static.ExportError):
                        static.export(service, Path(folder, service))


class FundDirectoryTests(unittest.TestCase):
    """Rejected: a missing or mismatched fund file used to drop funds.html without a word."""

    snapshot = {"snapshot_id": "s1", "source_sha256": "a", "reporting_period": "2025Q4", "content_sha256": "c",
                "published_at": "2026-11-13T07:26:28+00:00", "pages": {"gps.html": "<html></html>"}}

    def gp_files(self, path, snapshot=None):
        from services.gp.web import app as web
        with patch.object(web, "load_last_good", return_value=snapshot or self.snapshot), \
                patch.dict(os.environ, {"GP_FUND_SUPPLEMENT_PATH": str(path)}):
            return static._gp()

    def test_missing_fund_file_stops_the_export(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(static.ExportError, "fund directory file is missing"):
            self.gp_files(Path(folder, "none.json.gz"))

    def test_fund_file_for_another_publication_stops_the_export(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "funds.json.gz")
            with gzip.open(path, "wt", encoding="utf-8") as handle:
                json.dump({"schema": "kpef-gp-fund-supplement-v1", "service": "gp", "base_snapshot_id": "older",
                           "base_source_sha256": "a", "base_reporting_period": "2025Q4", "base_content_sha256": "c"}, handle)
            with self.assertRaisesRegex(static.ExportError, "does not match the published GP copy"):
                self.gp_files(path)

    def test_a_publication_with_its_own_fund_page_needs_no_file(self):
        own = {**self.snapshot, "pages": {"gps.html": "", "funds.html": ""}}
        with tempfile.TemporaryDirectory() as folder:
            _app, files, _moves, _swaps, _identity = self.gp_files(Path(folder, "none"), own)
        self.assertEqual("/funds.html", files["funds.html"])


class MovedAddressTests(unittest.TestCase):
    """Rejected: old Brief and GP addresses that the Flask apps answered were lost."""

    def test_every_old_brief_address_has_a_rule(self):
        moves = static._brief_moves("https://gp.example", "https://lp.example")
        rules = {line.split()[0]: line.split()[1:] for line in moves}
        for old, target in {"/gps": "https://gp.example/gps", "/gps.html": "https://gp.example/gps",
                            "/market": "https://gp.example/market", "/market.html": "https://gp.example/market",
                            "/lp-notices.html": "https://lp.example/", "/daily-news.html": "/",
                            "/daily-news": "/", "/static/service.css": "/assets/service.css",
                            "/gp-*": "https://gp.example/gp-:splat", "/person-*": "https://gp.example/person-:splat",
                            "/samples/lp/*": "https://lp.example/:splat"}.items():
            self.assertEqual(target, rules[old][0], old)
        # The same page under another name answers 200, as Flask did, without a second hop.
        self.assertEqual("200", rules["/daily-news.html"][1])
        self.assertEqual("200", rules["/static/service.css"][1])

    def test_gp_answers_the_old_stylesheet_address(self):
        self.assertIn("/static/service.css /assets/service.css 200", static.GP_MOVES)

    def test_brief_rules_end_on_a_file_or_another_service(self):
        with tempfile.TemporaryDirectory() as folder:
            brief_export(folder, [issue()])
            out = Path(folder, "site")
            for path in ("/gps.html", "/daily-news.html", "/static/service.css", "/index.html", "/gp-2.html"):
                hops, end = static.follow(out, path)
                self.assertLessEqual(len(hops), 2, path)
                self.assertTrue(end.startswith(("https://", "file:")), (path, end))

    def test_a_rule_loop_or_a_dead_end_stops_the_export(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            (out / "index.html").write_text("x", encoding="utf-8")
            (out / "_redirects").write_text("/a /b 302\n/b /a 302\n", encoding="utf-8")
            with self.assertRaisesRegex(static.ExportError, "loops"):
                static.check_moves(out)
            (out / "_redirects").write_text("/a /nothing 302\n", encoding="utf-8")
            with self.assertRaisesRegex(static.ExportError, "ends nowhere"):
                static.check_moves(out)
            # The host itself moves /x.html to /x; a rule from /x back to /x.html would never end.
            (out / "page.html").write_text("x", encoding="utf-8")
            (out / "_redirects").write_text("/page /page.html 301\n", encoding="utf-8")
            with self.assertRaises(static.ExportError):
                static.check_moves(out)


class FreshnessTests(unittest.TestCase):
    """Rejected: an older copy could replace a newer one at the new address."""

    brief = {"service": "newsletter", "runtime": "static", "report_date": "2026-12-22", "issue_count": 30, "article_count": 26}
    lp = {"service": "lp", "runtime": "static", "published_at": "2026-12-21T06:17:31.205964+00:00"}
    gp = {"service": "gp", "runtime": "static", "reporting_period": "2025Q4", "published_at": "2026-11-13T07:26:28+00:00"}

    def test_older_copy_is_refused_and_newer_or_same_is_allowed(self):
        for new, live in ((self.brief, {**self.brief, "report_date": "2026-12-23"}),
                          (self.lp, {**self.lp, "published_at": "2026-12-21T15:17:31+00:00"}),
                          (self.gp, {**self.gp, "reporting_period": "2026Q1", "published_at": "2026-01-01T00:00:00+00:00"})):
            with self.assertRaisesRegex(static.ExportError, "older", msg=new["service"]):
                static.compare_with_live(new, "https://x.example", get=answer(200, live))
            self.assertEqual("older allowed", static.compare_with_live(new, "https://x.example", allow_older=True,
                                                                         get=answer(200, live)))
        self.assertEqual("same", static.compare_with_live(self.lp, "https://x.example", get=answer(200, self.lp)))
        newer = {**self.lp, "published_at": "2026-12-21T16:00:00+09:00"}  # 07:00 UTC, after 06:17 UTC
        self.assertEqual("newer", static.compare_with_live(newer, "https://x.example", get=answer(200, self.lp)))

    def test_brief_compares_only_the_date(self):
        # Removing a same-day duplicate article is a normal update, not an older copy.
        fewer = {**self.brief, "article_count": 25}
        self.assertEqual("same", static.compare_with_live(fewer, "https://x.example", get=answer(200, self.brief)))
        self.assertEqual("same", static.compare_with_live({**self.brief, "issue_count": 29}, "https://x.example",
                                                          get=answer(200, self.brief)))

    def test_a_person_may_upload_over_a_site_that_answers_oddly(self):
        # A Pages project with nothing uploaded yet may answer 522 or similar.
        for status in (522, 500, 403):
            self.assertEqual("unconfirmed allowed", static.compare_with_live(
                self.lp, "https://x.example", allow_older=True, get=answer(status)))
        # Another service answering is never overwritten, even by hand.
        with self.assertRaisesRegex(static.ExportError, "belongs to"):
            static.compare_with_live(self.lp, "https://x.example", allow_older=True, get=answer(200, self.gp))

    def test_a_caller_cannot_turn_on_the_manual_allowance(self):
        flow = (Path(static.ROOT) / ".github/workflows/deploy-static-site.yml").read_text(encoding="utf-8")
        called = flow[flow.index("  workflow_call:"):flow.index("permissions:")]
        self.assertNotIn("allow_older", called)
        self.assertIn("ALLOW_OLDER: ${{ github.event_name == 'workflow_dispatch' && inputs.allow_older == true }}", flow)

    def test_only_a_clear_absence_counts_as_the_first_upload(self):
        self.assertEqual("first", static.compare_with_live(self.lp, "https://x.example", get=answer(404)))
        for status, body in ((500, None), (403, None), (402, None), (200, None), (200, {"service": "gp"}),
                             (200, {**self.lp, "published_at": None}), (200, {**self.lp, "runtime": "vercel-flask"})):
            with self.assertRaises(static.ExportError, msg=(status, body)):
                static.compare_with_live(self.lp, "https://x.example", get=answer(status, body))

    def test_connection_failures_are_not_a_first_upload(self):
        def refused(_request, timeout):
            raise URLError(ConnectionRefusedError(61, "refused"))

        def no_such_name(_request, timeout):
            raise URLError(socket.gaierror(socket.EAI_NONAME, "unknown"))

        def name_lookup_later(_request, timeout):
            raise URLError(socket.gaierror(socket.EAI_AGAIN, "try again"))
        for opener in (refused, name_lookup_later):
            with self.assertRaises(static.ExportError, msg=opener.__name__):
                static.compare_with_live(self.lp, "https://x.example",
                                         get=lambda url, opener=opener: static.read_health(url, opener=opener))
        self.assertEqual("first", static.compare_with_live(
            self.lp, "https://x.example", get=lambda url: static.read_health(url, opener=no_such_name)))

    def test_lp_health_names_its_publication_time(self):
        from services.lp.web import app as web
        snapshot = {"run_id": "r", "published_at": "2026-12-21T06:17:31+00:00", "pages": {"index.html": "<html></html>"}}
        with patch.object(web, "load_last_good", return_value=snapshot):
            _app, _files, _moves, _swaps, identity = static._lp()
        self.assertEqual("2026-12-21T06:17:31+00:00", identity["published_at"])
        with patch.object(web, "load_last_good", return_value={**snapshot, "published_at": None}), \
                self.assertRaisesRegex(static.ExportError, "publication time"):
            static._lp()


class ReaderRestoreTests(unittest.TestCase):
    """Rejected: the export replaced each app's readers for good, so later tests in the same
    process (services.gp.tests.test_gp_last_good) read nothing live."""

    def readers(self):
        from services.gp.web import app as gp
        from services.lp.web import app as lp
        from services.newsletter.web import app as brief
        return [brief.load_archive, lp.fetch_lp_program_page, gp.fetch_active_snapshot, gp.fetch_active_gp_page]

    def test_readers_come_back_after_success_and_failure(self):
        from services.gp.web import app as gp
        from services.lp.web import app as lp
        before = self.readers()
        with tempfile.TemporaryDirectory() as folder:
            brief_export(folder, [issue()])
            self.assertEqual(before, self.readers())
            snapshot = {"run_id": "r", "published_at": "2026-12-21T06:17:31+00:00", "pages": {"index.html": "<html></html>"}}
            with patch.object(lp, "load_last_good", return_value=snapshot), self.assertRaises(Exception):
                static.export("lp", Path(folder, "lp"))
            self.assertEqual(before, self.readers())
            own = {"snapshot_id": "s", "reporting_period": "2025Q4", "published_at": "2026-11-13T07:26:28+00:00",
                   "pages": {"gps.html": "", "funds.html": ""}}
            with patch.object(gp, "load_last_good", return_value=own), self.assertRaises(Exception):
                static.export("gp", Path(folder, "gp"))
            self.assertEqual(before, self.readers())


class DeployAddressTests(unittest.TestCase):
    """Rejected: a deploy without the new addresses kept links to the paused vercel.app hosts."""

    def test_deploy_needs_three_distinct_https_addresses_of_the_right_service(self):
        self.assertEqual("https://lp.example", static.check_addresses(ADDRESSES)["lp"])
        for change in ({"GP_PUBLIC_URL": ""}, {"GP_PUBLIC_URL": "http://gp.example"},
                       {"GP_PUBLIC_URL": "https://lp.example/"}, {"GP_PUBLIC_URL": "https://kpef-gp.vercel.app"},
                       {"LP_PUBLIC_URL": "https://kpef-gp.pages.dev"}, {"GP_PUBLIC_URL": "https://gp.example/?a=1"}):
            with self.assertRaises(static.ExportError, msg=change):
                static.check_addresses({**ADDRESSES, **change})

    def test_deploy_export_refuses_without_addresses(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(static.ExportError, "NEWSLETTER_PUBLIC_URL"):
            brief_export(folder, [issue()], env={**ADDRESSES, "NEWSLETTER_PUBLIC_URL": ""}, deploy=True,
                         get=answer(404))

    def test_deploy_export_checks_the_live_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            live = {"service": "newsletter", "runtime": "static", "report_date": "2026-12-22", "issue_count": 1, "article_count": 1}
            with self.assertRaisesRegex(static.ExportError, "older"):
                brief_export(folder, [issue()], deploy=True, get=answer(200, live))
            self.assertEqual("first", brief_export(folder, [issue()], deploy=True, get=answer(404))["live"])

    def test_a_paused_address_left_in_a_file_stops_a_deploy(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.js").write_text('fetch("https://kpef-lp.vercel.app/x")', encoding="utf-8")
            with self.assertRaisesRegex(static.ExportError, "vercel.app"):
                static.check_no_paused_addresses(Path(folder))


if __name__ == "__main__":
    unittest.main()
