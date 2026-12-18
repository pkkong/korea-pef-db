"""E-3 step 2: FSS fund directory page (funds.html) behind GP_FUND_DIRECTORY."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.gp.src import gp_fund_directory as fd  # noqa: E402
from services.gp.src import gp_service_pages  # noqa: E402
from services.gp.src import sync_gp_public_read_model as publisher  # noqa: E402
from services.gp.src import hydrate_gp_lp_context as lp_context  # noqa: E402
from services.gp.src import lp_fund_formation_candidates as formation  # noqa: E402
from services.gp.web import app as web_app  # noqa: E402
from services.gp.web import gp_last_good, gp_public_data  # noqa: E402

FSS_Q4 = "https://www.fss.or.kr/fss/bbs/B0000079/view.do?nttId=219017&menuNo=200111"
FSS_Q3 = "https://www.fss.or.kr/fss/bbs/B0000079/view.do?nttId=210000&menuNo=200111"


def fund_db(rows: list[tuple]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """CREATE TABLE fund_master (fund_id TEXT, fund_name TEXT, fund_type_master TEXT,
        established_date TEXT, active_in_latest_period INTEGER, last_seen_period TEXT,
        latest_commitment_trn_krw REAL, latest_canonical_gp_names TEXT, latest_source_url TEXT)"""
    )
    conn.executemany("INSERT INTO fund_master VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    return conn


ROWS = [
    ("F1", "엠비케이파트너스오호사모투자합자회사", "PEF", "2020-04-10", 1, "2025Q4", 4.5, "엠비케이파트너스", FSS_Q4),
    ("F2", "공동운용제1호사모투자합자회사", "PEF", "2023-06-01", 1, "2025Q4", 0.12345,
     "가운용; 나운용; 가운용", FSS_Q4),
    ("F3", "사라진제2호사모투자합자회사", "PEF", "2015-01-31", 0, "2025Q3", None, "동명운용", FSS_Q3),
    ("F4", "날짜없음사모투자합자회사", "PEF", "미상", 1, "2025Q4", 0, "", "http://insecure.example/x"),
    ("F5", "", "PEF", "2020-01-01", 1, "2025Q4", 1.0, "가운용", FSS_Q4),
]


class FundDirectoryReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.funds = fd.read_fund_directory(fund_db(ROWS), {"엠비케이파트너스": "gp-283.html"})
        self.by_id = {f["fund_id"]: f for f in self.funds}

    def test_reads_every_named_fund_ordered_by_disclosed_amount(self) -> None:
        self.assertEqual([f["fund_id"] for f in self.funds], ["F1", "F2", "F4", "F3"])  # unknown amounts tie, then name

    def test_amounts_are_disclosed_values_only(self) -> None:
        self.assertEqual(self.by_id["F1"]["amount_100mn"], 45000.0)
        self.assertEqual(self.by_id["F2"]["amount_100mn"], 1234.5)
        self.assertIsNone(self.by_id["F3"]["amount_100mn"])
        self.assertIsNone(self.by_id["F4"]["amount_100mn"])
        self.assertEqual(fd.amount_label(45000.0), "4.5조원")
        self.assertEqual(fd.amount_label(20000.0), "2.0조원")
        self.assertEqual(fd.amount_label(1234.5), "1,234억원")
        self.assertEqual(fd.amount_label(None), "—")

    def test_joint_managers_kept_together_and_unique_profiles_linked(self) -> None:
        self.assertEqual([g["name"] for g in self.by_id["F2"]["gps"]], ["가운용", "나운용"])
        self.assertEqual(self.by_id["F1"]["gps"], [{"name": "엠비케이파트너스", "page": "gp-283.html"}])
        self.assertEqual(self.by_id["F3"]["gps"], [{"name": "동명운용", "page": ""}])

    def test_invalid_dates_and_non_https_sources_are_dropped(self) -> None:
        self.assertEqual(self.by_id["F4"]["established"], "")
        self.assertEqual(self.by_id["F4"]["source_url"], "")

    def test_missing_fund_master_returns_nothing(self) -> None:
        self.assertEqual(fd.read_fund_directory(sqlite3.connect(":memory:"), {}), [])

    def test_quarter_with_two_bulletins_gets_no_source_link(self) -> None:
        funds = [dict(f) for f in self.funds]
        funds[1]["source_url"] = FSS_Q3
        self.assertNotIn("2025Q4", fd.period_sources(funds))
        self.assertEqual(fd.period_sources(self.funds), {"2025Q3": FSS_Q3, "2025Q4": FSS_Q4})


class FundDirectoryRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.funds = fd.read_fund_directory(fund_db(ROWS), {"엠비케이파트너스": "gp-283.html"})
        self.body = fd.render_fund_directory_body(self.funds, "2025Q4")

    def test_absent_fund_is_not_called_dissolved(self) -> None:
        self.assertIn("최근 공시에 없음", self.body)
        rows = re.findall(r'<article class="fund-row".*?</article>', self.body, re.S)
        self.assertFalse(any("청산" in row for row in rows))
        self.assertIn('data-active="0"', self.body)
        self.assertEqual(self.body.count('<article class="fund-row"'), 4)

    def test_hero_counts_active_funds_in_latest_period(self) -> None:
        # Default chip is 운용중, so the first count is the latest-period active funds.
        self.assertIn('2025년 4분기</a> 금감원 공시 기준 · <span id="fundVisibleCount">3개</span>', self.body)

    def test_period_named_once_and_only_dropped_funds_say_when(self) -> None:
        self.assertEqual(self.body.count('data-src="2025Q4"'), 1)  # the summary line only
        self.assertIn('마지막 공시 <a class="fund-source" data-src="2025Q3"', self.body)
        self.assertNotIn("공시 원문", self.body)

    def test_profile_link_joint_badge_and_source_map(self) -> None:
        self.assertIn('<a href="gp-283.html">엠비케이파트너스</a>', self.body)
        self.assertIn("공동운용", self.body)
        match = re.search(r'<script type="application/json" id="fundSources">(.*?)</script>', self.body, re.S)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group(1)), {"2025Q3": FSS_Q3, "2025Q4": FSS_Q4})
        self.assertIn('data-src="2025Q4"', self.body)

    def test_names_are_escaped(self) -> None:
        funds = fd.read_fund_directory(
            fund_db([("X", "<b>펀드</b>", "PEF", "2020-01-01", 1, "2025Q4", 1, "a<script>", FSS_Q4)]), {})
        body = fd.render_fund_directory_body(funds, "2025Q4")
        self.assertNotIn("<b>펀드", body)
        self.assertNotIn("a<script>", body)

    def test_script_paginates_and_keeps_url_state(self) -> None:
        script = fd.fund_directory_script()
        self.assertIn("50", script)
        self.assertIn("fundSources", script)


class FundDirectoryFlagTests(unittest.TestCase):
    def test_flag_off_by_default_and_hides_tab(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(fd.FUND_DIRECTORY_FLAG, None)
            self.assertFalse(fd.fund_directory_enabled())
            self.assertNotIn("funds.html", gp_service_pages._render_service_header("gp"))

    def test_flag_on_shows_tab_and_marks_current(self) -> None:
        with patch.dict(os.environ, {fd.FUND_DIRECTORY_FLAG: "1"}):
            self.assertTrue(fd.fund_directory_enabled())
            header = gp_service_pages._render_service_header("fund")
        self.assertIn('href="funds.html" aria-current="page">펀드</a>', header)

    def test_unique_profile_pages_skips_shared_names(self) -> None:
        gps = [
            {"standard_gp_name": "가운용", "profile_page": "gp-1.html"},
            {"standard_gp_name": "동명", "profile_page": "gp-2.html"},
            {"standard_gp_name": "동명", "profile_page": "gp-3.html"},
            {"standard_gp_name": "무페이지", "profile_page": ""},
        ]
        self.assertEqual(gp_service_pages._unique_profile_pages(gps), {"가운용": "gp-1.html"})

    def test_rendered_page_uses_gp_shell(self) -> None:
        funds = fd.read_fund_directory(fund_db(ROWS), {})
        with patch.dict(os.environ, {fd.FUND_DIRECTORY_FLAG: "1"}):
            page = gp_service_pages._render_fund_directory_page("2026-12-11", funds)
        self.assertIn("<title>PEF 펀드 목록 - GP</title>", page)
        self.assertIn('class="gp-shell"', page)
        self.assertIn("PEF 펀드 탐색", page)


class FundDirectoryPublicationTests(unittest.TestCase):
    def test_publisher_includes_funds_only_when_built_in_runtime_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            site = Path(temp)
            for name in ("market.html", "gps.html", "gp-9.html", "gp-10.html", "person-2.html"):
                (site / name).write_text(name, encoding="utf-8")
            without = publisher.public_page_paths(site)
            self.assertNotIn("funds.html", without)
            (site / "funds.html").write_text("funds", encoding="utf-8")
            paths = publisher.public_page_paths(site)
        self.assertEqual(paths[:3], ("market.html", "gps.html", "funds.html"))
        self.assertEqual(list(paths), gp_last_good.publication_order(paths))

    def test_runtime_digest_matches_publisher_with_and_without_funds(self) -> None:
        for names in (["market.html", "gps.html", "gp-2.html"],
                      ["market.html", "gps.html", "funds.html", "gp-2.html", "person-1.html"]):
            pages = {name: f"<html>{name}</html>" for name in names}
            hashes = {name: hashlib.sha256(html.encode()).hexdigest() for name, html in pages.items()}
            expected = publisher._snapshot_content_sha256(
                [(name, hashes[name]) for name in gp_last_good.publication_order(names)])
            self.assertEqual(gp_last_good.content_sha256(hashes), expected)

    def test_funds_is_a_public_page_name(self) -> None:
        self.assertTrue(gp_public_data.is_public_page_name("funds.html"))
        self.assertFalse(gp_public_data.is_public_page_name("funds.html?x=1"))

    def test_fund_routes_read_published_page(self) -> None:
        def page(name):
            return {"page_html": f"<main>{name}</main>", "snapshot_id": "s", "reporting_period": "2025Q4",
                    "as_of_date": "2025-12-31", "source_sha256": "a" * 64}
        with patch.dict(os.environ, {"GP_LAST_GOOD_PATH": os.devnull + ".missing", "GP_LIVE_RETRY_SECONDS": "0"}), \
                patch.dict(web_app._GP_PAGE_CACHE, {"snapshot_id": "", "pages": {}}, clear=True), \
                patch.object(web_app, "fetch_active_snapshot",
                             side_effect=gp_public_data.GPPublicDataError("pre-check disabled")), \
                patch.object(web_app, "fetch_active_gp_page", side_effect=page):
            client = web_app.app.test_client()
            for path in ("/funds", "/funds.html"):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn("funds.html", response.get_data(as_text=True))


PROGRAM_URL = "https://kpef-lp.vercel.app/program-geps-2024-a055fa44d647e750.html"


def commitment_row(**changes):
    row = {"lpCode": "geps", "lpName": "공무원연금공단", "programId": "geps-2024-a055fa44d647e750",
           "programName": "2024년 국내 사모대체 블라인드펀드(PEF)", "programUrl": PROGRAM_URL,
           "gpName": "엠비케이파트너스", "stage": "committed", "fundName": "엠비케이파트너스오호사모투자합자회사",
           "fssFundId": "23474", "amountKrw": 40_000_000_000, "asOf": "2025-01-02",
           "sourceUrl": "https://gp.example/news"}
    row.update(changes)
    return row


class LpFundCommitmentTests(unittest.TestCase):
    """E-3 step 3: LP-reviewed facts reach the fund row only by FSS fund ID."""

    def hydrated(self, payload):
        conn = fund_db([("23474", *ROWS[0][1:])])
        lp_context.ensure_lp_context_schema(conn)
        count = lp_context._hydrate_fund_commitments(conn, payload)
        return conn, count

    def test_only_complete_https_rows_with_fss_ids_are_kept(self):
        rows = [commitment_row(fssFundId="23474"), commitment_row(fssFundId=""),
                commitment_row(fssFundId="23474", sourceUrl="http://x"),
                commitment_row(fssFundId="23474", stage="selected"),
                commitment_row(fssFundId="23474", stage="formed", amountKrw=True)]
        conn, count = self.hydrated({"fundCommitments": rows})
        self.assertEqual(count, 2)
        amounts = [r[0] for r in conn.execute("SELECT amount_krw FROM lp_fund_commitment_link ORDER BY stage")]
        self.assertEqual(amounts, [40_000_000_000, None])

    def test_older_context_without_facts_clears_previous_rows(self):
        conn, _ = self.hydrated({"fundCommitments": [commitment_row(fssFundId="23474")]})
        self.assertEqual(lp_context._hydrate_fund_commitments(conn, {"notices": []}), 0)
        self.assertEqual(conn.execute("SELECT count(*) FROM lp_fund_commitment_link").fetchone()[0], 0)

    def test_fund_row_shows_lp_stage_amount_and_source(self):
        conn = fund_db([("23474", *ROWS[0][1:]), *ROWS[1:]])
        lp_context.ensure_lp_context_schema(conn)
        lp_context._hydrate_fund_commitments(conn, {"fundCommitments": [
            commitment_row(stage="formed", amountKrw=None), commitment_row()]})
        funds = fd.read_fund_directory(conn, {})
        f1 = next(f for f in funds if f["fund_id"] == "23474")
        self.assertEqual([link["stage"] for link in f1["lp_links"]], ["formed", "committed"])
        body = fd.render_fund_directory_body(funds, "2025Q4")
        self.assertEqual(body.count('<p class="fund-lps">'), 1)
        self.assertIn("결성 확인", body)
        self.assertIn("약정 400억원", body)
        self.assertIn(f'href="{PROGRAM_URL}"', body)
        self.assertIn('href="https://gp.example/news"', body)

    def test_rows_carry_fund_id_for_exact_profile_links(self):
        funds = fd.read_fund_directory(fund_db(ROWS), {})
        body = fd.render_fund_directory_body(funds, "2025Q4")
        for fund in funds:
            self.assertEqual(body.count(f'data-fund-id="{fund["fund_id"]}"'), 1)
        script = fd.fund_directory_script()
        self.assertIn('if (fundId) return row.dataset.fundId === fundId;', script)
        self.assertIn('/^[0-9]+$/.test(params.get("fund")', script)

    def test_no_lp_table_means_no_lp_links(self):
        funds = fd.read_fund_directory(fund_db(ROWS), {})
        self.assertTrue(all(f["lp_links"] == [] for f in funds))
        self.assertNotIn('class="fund-lps"', fd.render_fund_directory_body(funds, "2025Q4"))


class FormationCandidateTests(unittest.TestCase):
    """Reviewer list only: same manager, established after the official selection."""

    CONTEXT = {"notices": [{"noticeId": "geps-2024", "lpName": "공무원연금공단", "programName": "2024 PEF",
                            "eventDate": "2024-06-28", "selectedGpNames": ["엠비케이 파트너스", "없는운용"]}]}

    def db(self):
        return fund_db([
            ("A", "엠비케이파트너스육호사모투자합자회사", "PEF", "2024-07-24", 1, "2025Q4", 4.141, "엠비케이파트너스", FSS_Q4),
            ("B", "엠비케이공동투자사모투자합자회사", "PEF", "2025-02-26", 1, "2025Q4", 0.149, "엠비케이파트너스; 공동운용", FSS_Q4),
            ("C", "엠비케이이전펀드", "PEF", "2024-06-01", 1, "2025Q4", 1.0, "엠비케이파트너스", FSS_Q4),
            ("D", "엠비케이먼훗날", "PEF", "2027-01-01", 1, "2025Q4", 1.0, "엠비케이파트너스", FSS_Q4),
        ])

    def test_window_and_name_match(self):
        rows = formation.candidates(self.CONTEXT, self.db(), 730)
        self.assertEqual([r["fss_fund_id"] for r in rows], ["A", "B"])
        self.assertEqual(rows[0]["days_after_selection"], 26)
        self.assertEqual(rows[1]["joint_managers"], "엠비케이파트너스; 공동운용")
        self.assertTrue(all(r["review_status"].startswith("candidate") for r in rows))

    def test_reviewed_rows_are_marked(self):
        rows = formation.candidates(self.CONTEXT, self.db(), 730, {("geps-2024", "A")})
        self.assertEqual([r["review_status"] for r in rows], ["reviewed", "candidate: official source needed"])

    def test_writes_review_csv_outside_public_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "ctx.json").write_text(json.dumps(self.CONTEXT, ensure_ascii=False), encoding="utf-8")
            db_path = root / "pe.db"
            disk = sqlite3.connect(db_path)
            self.db().backup(disk)
            disk.close()
            out = root / "out.csv"
            self.assertEqual(formation.main(["--context", str(root / "ctx.json"), "--db", str(db_path),
                                             "--out", str(out)]), 0)
            lines = out.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0].split(","), list(formation.COLUMNS))
        self.assertEqual(len(lines), 3)
        self.assertTrue(str(formation.DEFAULT_OUT).startswith(str(ROOT / "exports")))


if __name__ == "__main__":
    unittest.main()
