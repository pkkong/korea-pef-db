"""E-3: funds.html packaged beside a verified GP snapshot (no new publication)."""
from __future__ import annotations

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

from services.gp.src import build_gp_fund_supplement as builder  # noqa: E402
from services.gp.web import gp_fund_supplement as supp  # noqa: E402
from services.gp.web import gp_last_good  # noqa: E402

SOURCE = "ec864d1a2f1643d8c31127383879d12d06aad1e9f57c75cf21d520fb5971be0b"
FSS = "https://www.fss.or.kr/fss/bbs/B0000079/view.do?nttId=219017&menuNo=200111"
NAV = ('<nav class="brief-section-tabs gp-section-tabs" aria-label="GP 메뉴">\n'
       '        <a class="brief-section-tab" href="market.html">MARKET</a>\n'
       '        <a class="brief-section-tab active" href="gps.html" aria-current="page">GP</a>\n      </nav>')
GPS = ("<!doctype html><html><body>" + NAV
       + '<article class="gp-card" data-url="gp-2.html" data-profile="detail" data-name="가운용"><h2>가운용</h2></article>'
       + '<article class="gp-card" data-url="gp-3.html" data-profile="detail" data-name="동명운용"></article>'
       + '<article class="gp-card" data-url="" data-profile="fss-name-only" data-name="동명운용"></article>'
       + '<article class="gp-card" data-url="gp-9.html" data-profile="detail" data-name="없는페이지운용"></article>'
       + "2025Q4</body></html>")


def snapshot(pages: dict[str, str] | None = None) -> dict:
    pages = pages or {"market.html": "<!doctype html>" + NAV + "2025Q4", "gps.html": GPS,
                      "gp-2.html": "<!doctype html>" + NAV + "가운용", "gp-3.html": "<!doctype html>" + NAV}
    hashes = {name: gp_last_good._sha256(html) for name, html in pages.items()}
    digest = gp_last_good.content_sha256(hashes)
    identity = {"snapshot_id": f"fss-2025q4-{SOURCE[:12]}-{digest[:12]}", "reporting_period": "2025Q4",
                "as_of_date": "2025-12-31", "source_sha256": SOURCE, "published_at": "2026-11-13T07:26:28+00:00"}
    return gp_last_good.build_snapshot(identity, pages, source="test")


def fund_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE fund_master (fund_id TEXT, fund_name TEXT, fund_type_master TEXT,
        established_date TEXT, active_in_latest_period INTEGER, last_seen_period TEXT,
        latest_commitment_trn_krw REAL, latest_canonical_gp_names TEXT, latest_source_url TEXT)"""
    )
    conn.executemany("INSERT INTO fund_master VALUES (?,?,?,?,?,?,?,?,?)", [
        ("1", "가운용제1호사모투자합자회사", "PEF", "2021-01-01", 1, "2025Q4", 1.0, "가운용", FSS),
        ("2", "동명제1호사모투자합자회사", "PEF", "2022-01-01", 1, "2025Q4", 0.5, "동명운용", FSS),
        ("3", "공동제1호사모투자합자회사", "PEF", "2023-01-01", 1, "2025Q4", 0.2, "가운용; 없는페이지운용", FSS),
    ])
    conn.commit()
    conn.close()


class BuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base = snapshot()
        gp_last_good.write_snapshot(self.base, self.root / "base.json.gz")
        fund_db(self.root / "pe.db")
        self.env = patch.dict(os.environ, {"NEWSLETTER_SKIP_BRAND_ASSET_DOWNLOADS": "1"})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.tmp.cleanup()

    def build(self) -> dict:
        with patch.object(builder, "check_source", return_value=SOURCE):
            supplement, _ = builder.build(self.root / "pe.db", self.root / "base.json.gz", "2026-12-11")
        return supplement

    def test_profile_links_only_for_unique_names_with_snapshot_pages(self) -> None:
        self.assertEqual(builder.snapshot_profile_pages(self.base), {"가운용": "gp-2.html"})
        html = self.build()["page"]["html"]
        self.assertIn('href="gp-2.html"', html)
        self.assertNotIn('href="gp-3.html"', html)  # 동명운용 has two cards
        self.assertNotIn('href="gp-9.html"', html)  # page not in the snapshot
        self.assertIn(">펀드<", html)

    def test_supplement_is_bound_to_the_snapshot(self) -> None:
        supplement = self.build()
        self.assertEqual(supplement["base_snapshot_id"], self.base["snapshot_id"])
        self.assertEqual(supplement["fund_count"], 3)
        other = snapshot({**{k: v["html"] for k, v in self.base["pages"].items()}, "gp-3.html": "<!doctype html>x"})
        with self.assertRaises(supp.GPFundSupplementError):
            supp.verify_supplement(supplement, other)
        tampered = {**supplement, "page": {**supplement["page"], "html": supplement["page"]["html"] + " "}}
        with self.assertRaises(supp.GPFundSupplementError):
            supp.verify_supplement(tampered, self.base)

    def test_link_outside_snapshot_is_rejected(self) -> None:
        supplement = self.build()
        html = supplement["page"]["html"].replace('href="gp-2.html"', 'href="gp-77.html"')
        bad = {**supplement, "page": {"html": html, "sha256": supp._sha256(html)}}
        with self.assertRaises(supp.GPFundSupplementError):
            supp.verify_supplement(bad, self.base)

    def test_source_hash_must_match_versioned_raw_file(self) -> None:
        self.assertEqual(builder.check_source(self.base, builder.DEFAULT_REGISTRY), SOURCE)
        with self.assertRaises(builder.FundSupplementBuildError):
            builder.check_source({**self.base, "source_sha256": "0" * 64}, builder.DEFAULT_REGISTRY)

    def test_other_period_is_rejected(self) -> None:
        conn = sqlite3.connect(self.root / "pe.db")
        conn.execute("UPDATE fund_master SET last_seen_period='2025Q3'")
        conn.commit()
        conn.close()
        with self.assertRaises(builder.FundSupplementBuildError):
            self.build()

    def test_snapshot_with_own_funds_page_ignores_supplement(self) -> None:
        supplement = self.build()
        pages = {**{k: v["html"] for k, v in self.base["pages"].items()}, "funds.html": "<!doctype html>own"}
        with self.assertRaises(supp.GPFundSupplementError):
            supp.verify_supplement({**supplement, "base_snapshot_id": snapshot(pages)["snapshot_id"]}, snapshot(pages))

    def test_runtime_serves_supplement_and_adds_tab_once(self) -> None:
        supplement = self.build()
        supp.write_supplement(supplement, self.base, self.root / "supp.json.gz")
        from services.gp.web import app as web_app

        env = {"GP_LAST_GOOD_PATH": str(self.root / "base.json.gz"),
               "GP_FUND_SUPPLEMENT_PATH": str(self.root / "supp.json.gz")}
        unavailable = OSError("402")
        with patch.dict(os.environ, env), \
                patch.object(web_app, "fetch_active_snapshot", side_effect=unavailable), \
                patch.object(web_app, "fetch_active_gp_page", side_effect=unavailable):
            web_app._GP_PAGE_CACHE.clear()
            web_app._GP_LIVE_STATE.update(retry_at=0.0, error=None)
            client = web_app.app.test_client()
            funds = client.get("/funds.html")
            self.assertEqual(funds.status_code, 200)
            self.assertEqual(funds.headers["X-GP-Page-Source"], "fss-fund-supplement")
            gps = client.get("/gps.html").get_data(as_text=True)
            self.assertEqual(gps.count(">FUND<"), 1)
            self.assertIn('href="/funds.html">FUND<', gps)
            self.assertEqual(client.get("/health.json").get_json()["fund_supplement"]["fund_count"], 3)
        with patch.dict(os.environ, {**env, "GP_FUND_SUPPLEMENT_PATH": str(self.root / "missing.gz")}), \
                patch.object(web_app, "fetch_active_snapshot", side_effect=unavailable), \
                patch.object(web_app, "fetch_active_gp_page", side_effect=unavailable):
            web_app._GP_PAGE_CACHE.clear()
            client = web_app.app.test_client()
            self.assertEqual(client.get("/funds.html").status_code, 404)
            self.assertNotIn(">FUND<", client.get("/gps.html").get_data(as_text=True))


class LiveRecoveryTests(BuildTests):
    """REST back: same publication keeps the supplement; a new one wins."""

    def client(self, live_id: str, live_pages: dict[str, str]):
        from services.gp.web import app as web_app
        from services.gp.web.gp_public_data import GPPageNotFound

        supp.write_supplement(self.build(), self.base, self.root / "supp.json.gz")
        identity = {"snapshot_id": live_id, "reporting_period": "2025Q4", "as_of_date": "2025-12-31",
                    "source_sha256": SOURCE}

        def live_page(name: str) -> dict:
            if name not in live_pages:
                raise GPPageNotFound(name)
            return {**identity, "page_html": live_pages[name]}

        patches = [
            patch.dict(os.environ, {"GP_LAST_GOOD_PATH": str(self.root / "base.json.gz"),
                                    "GP_FUND_SUPPLEMENT_PATH": str(self.root / "supp.json.gz")}),
            patch.object(web_app, "fetch_active_snapshot", return_value=identity),
            patch.object(web_app, "fetch_active_gp_page", side_effect=live_page),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        web_app._GP_PAGE_CACHE.clear()
        web_app._GP_LIVE_STATE.update(retry_at=0.0, error=None)
        return web_app.app.test_client()

    def test_same_snapshot_live_keeps_funds_tab_and_source_header(self) -> None:
        pages = {k: v["html"] for k, v in self.base["pages"].items()}
        client = self.client(self.base["snapshot_id"], pages)
        funds = client.get("/funds.html")
        self.assertEqual(funds.status_code, 200)
        self.assertEqual(funds.headers["X-GP-Page-Source"], "fss-fund-supplement")
        self.assertEqual(funds.headers["X-GP-Data-Source"], "supabase-public-snapshot")
        self.assertEqual(funds.headers["X-GP-Snapshot-Id"], self.base["snapshot_id"])
        for path in ("/gps.html", "/market.html", "/gp-2.html"):
            page = client.get(path)
            self.assertEqual(page.headers["X-GP-Data-Source"], "supabase-public-snapshot")
            self.assertEqual(page.get_data(as_text=True).count('href="/funds.html">FUND<'), 1, path)
        self.assertEqual(client.get("/health.json").get_json()["status"], "ok")

    def test_new_snapshot_without_funds_drops_tab_and_page(self) -> None:
        client = self.client("fss-2026q1-aaaaaaaaaaaa-bbbbbbbbbbbb",
                             {"gps.html": GPS.replace("2025Q4", "2026Q1"), "market.html": "<!doctype html>" + NAV})
        self.assertEqual(client.get("/funds.html").status_code, 404)
        self.assertNotIn(">FUND<", client.get("/gps.html").get_data(as_text=True))

    def test_new_snapshot_with_its_own_funds_page_wins(self) -> None:
        own = "<!doctype html>" + NAV.replace("</nav>", '<a href="funds.html">FUND</a></nav>') + "own funds"
        client = self.client("fss-2026q1-aaaaaaaaaaaa-cccccccccccc", {"funds.html": own, "gps.html": GPS})
        funds = client.get("/funds.html")
        self.assertIn("own funds", funds.get_data(as_text=True))
        self.assertNotIn("X-GP-Page-Source", funds.headers)
        self.assertNotIn('href="/funds.html">FUND<\n', client.get("/gps.html").get_data(as_text=True))

    def test_bundle_hash_must_match(self) -> None:
        supplement = self.build()
        with self.assertRaises(supp.GPFundSupplementError):
            supp.verify_supplement({**supplement, "base_content_sha256": "0" * 64}, self.base)


class TabTests(unittest.TestCase):
    def test_add_fund_tab_is_idempotent_and_scoped(self) -> None:
        html = "<p>gps.html</p>" + NAV.replace('href="gps.html"', 'href="/gps.html"')
        once = supp.add_fund_tab(html)
        self.assertEqual(supp.add_fund_tab(once), once)
        self.assertEqual(once.count(">FUND<"), 1)
        self.assertEqual(supp.add_fund_tab("<nav class=\"other\">x</nav>"), "<nav class=\"other\">x</nav>")

    def test_fund_tab_label_follows_the_page_tabs(self) -> None:
        korean = NAV.replace(">MARKET<", ">시장<").replace(">GP<", ">운용사<").replace('href="gps.html"', 'href="/gps.html"')
        once = supp.add_fund_tab(korean)
        self.assertEqual(once.count('href="/funds.html">펀드<'), 1)
        self.assertNotIn(">FUND<", once)
        self.assertEqual(supp.add_fund_tab(once), once)


if __name__ == "__main__":
    unittest.main()
