from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.gp.src.gp_service_pages import _read_lp_signals
from services.gp.src.hydrate_gp_lp_context import hydrate_context


class GPLPContextTests(unittest.TestCase):
    def _create_gp_db(self, path: Path) -> None:
        with sqlite3.connect(path) as conn:
            conn.execute(
                "CREATE TABLE gp_house (gp_id INTEGER PRIMARY KEY, gp_name TEXT NOT NULL, gp_name_norm TEXT NOT NULL)"
            )
            conn.execute(
                """
                CREATE TABLE gp_profile (
                    source_gp_id INTEGER PRIMARY KEY,
                    standard_gp_name TEXT NOT NULL,
                    display_name_ko TEXT,
                    legal_entity_name_ko TEXT,
                    legal_entity_name_en TEXT,
                    alias_names TEXT,
                    raw_name_variants TEXT
                )
                """
            )
            conn.execute("INSERT INTO gp_house VALUES (2, '엠비케이파트너스', '엠비케이파트너스')")
            conn.execute(
                "INSERT INTO gp_profile VALUES (2, '엠비케이파트너스', '엠비케이파트너스', '', '', 'MBK', '')"
            )

    def test_hydrates_only_explicit_selected_gp_names(self) -> None:
        payload = {
            "schemaVersion": "lp-public-notice-context-v1",
            "reportDate": "2026-08-29",
            "notices": [
                {
                    "noticeId": "17",
                    "lpCode": "nps",
                    "lpName": "국민연금기금",
                    "title": "2026년 PEF 출자사업",
                    "eventType": "final_selection",
                    "eventDate": "2026-08-28",
                    "announcedDate": "2026-08-20",
                    "assetClass": "PEF",
                    "strategy": "Buyout",
                    "programName": "2026년 PEF 출자사업",
                    "allocationAmount": "2500",
                    "selectedGpNames": ["MBK"],
                    "noticeUrl": "https://example.test/notices/17",
                },
                {
                    "noticeId": "18",
                    "lpCode": "nps",
                    "lpName": "국민연금기금",
                    "title": "선정 결과 미확인 공고",
                    "selectedGpNames": ["알 수 없는 운용사"],
                    "noticeUrl": "https://example.test/notices/18",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "gp.db"
            self._create_gp_db(db_path)
            result = hydrate_context(db_path, payload)
            repeat_result = hydrate_context(db_path, payload)

            with sqlite3.connect(db_path) as conn:
                conn.row_factory = sqlite3.Row
                signal_rows = _read_lp_signals(conn)
                notice_count = conn.execute("SELECT COUNT(*) FROM lp_commitment_notice").fetchone()[0]

        self.assertEqual(result, repeat_result)
        self.assertEqual(result["public_notices"], 2)
        self.assertEqual(result["linked_notices"], 1)
        self.assertEqual(result["lp_gp_links"], 1)
        self.assertEqual(result["linked_gp_count"], 1)
        self.assertEqual(notice_count, 1)
        self.assertEqual(list(signal_rows), ["2"])
        signal = signal_rows["2"][0]
        self.assertEqual(signal["lp_name"], "국민연금기금")
        self.assertEqual(signal["event_type"], "final_selection")
        self.assertEqual(signal["notice_url"], "https://example.test/notices/17")

    def test_formation_follows_its_selection_and_is_not_a_fund_row(self) -> None:
        from services.gp.src.gp_service_pages import _render_profile_preview_activity_section as activity

        formed = {
            "programUrl": "https://example.test/notices/17", "gpName": "엠비케이파트너스", "stage": "formed",
            "fundName": "스케일업 리그 펀드", "fssFundId": "", "amountKrw": 1_000_000_000_000,
            "asOf": "2026-11-30", "sourceUrl": "https://www.fsc.go.kr/po010101/88289",
            "sourceKind": "government", "fundNameIsLegal": False,
        }
        payload = {
            "schemaVersion": "lp-public-notice-context-v1",
            "notices": [{"noticeId": "17", "lpCode": "kdb", "lpName": "한국산업은행", "title": "국민성장펀드",
                         "selectedGpNames": ["MBK"], "noticeUrl": "https://example.test/notices/17"}],
            "fundCommitments": [
                formed,
                {**formed, "fundName": "다른 운용사 펀드", "gpName": "알 수 없는 운용사"},  # GP not resolved
                {**formed, "fundName": "다른 사업 펀드", "programUrl": "https://example.test/notices/99"},
                {**formed, "fundName": "약정", "stage": "committed"},
                {**formed, "fundName": "비보안 원문", "sourceUrl": "http://www.fsc.go.kr/x"},
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "gp.db"
            self._create_gp_db(db_path)
            result = hydrate_context(db_path, payload)
            with sqlite3.connect(db_path) as conn:
                conn.row_factory = sqlite3.Row
                signals = _read_lp_signals(conn)
                fund_links = conn.execute("SELECT COUNT(*) FROM lp_fund_commitment_link").fetchone()[0]

        self.assertEqual(result["selection_formations"], 1)
        self.assertEqual(fund_links, 0)  # no FSS ID: never a fund-directory row
        self.assertEqual([f["fund_name"] for f in signals["2"][0]["formations"]], ["스케일업 리그 펀드"])
        html = activity({"lp_signals": signals["2"]})
        self.assertIn('<p class="gp-lp-formation" title="스케일업 리그 펀드 (원문에 법적 펀드명 없음 — 부문 이름)">'
                      '결성 완료 2026.11.30 · 결성 총액 1.0조원 · ', html)
        self.assertIn('rel="noreferrer">정부 발표 원문 ↗</a>', html)
        self.assertNotIn("스케일업 리그 펀드</", html)  # the name stays out of the visible text
        self.assertIn('href="https://www.fsc.go.kr/po010101/88289"', html)
        self.assertEqual(html.count("gp-lp-formation"), 1)
        self.assertNotIn("gp-profile-preview-fund", html)
        self.assertIn('data-profile-activity="lp"', html)

        without = activity({"lp_signals": [{**signals["2"][0], "formations": []}]})
        self.assertNotIn("결성", without)


class GPLPFormationLineTests(unittest.TestCase):
    """The link names the kind of official source; an unknown kind keeps the plain label."""

    def test_source_kind_labels_and_legal_name(self) -> None:
        from services.gp.src.gp_service_pages import _render_lp_formation

        base = {"as_of": "2026-11-30", "amount_krw": 580_000_000_000, "source_url": "https://example.test/src",
                "fund_name": "중형 리그 펀드"}
        labels = {"government": "정부 발표 원문 ↗", "lp_official": "기관 공식 원문 ↗",
                  "gp_official": "운용사 공식 원문 ↗", "fss_disclosure": "금감원 공시 ↗",
                  "press": "결성 원문 ↗", "": "결성 원문 ↗"}
        for kind, label in labels.items():
            self.assertIn(f">{label}</a>", _render_lp_formation({**base, "source_kind": kind}), kind)
        self.assertIn('title="중형 리그 펀드"', _render_lp_formation({**base, "fund_name_is_legal": True}))
        self.assertIn('title="중형 리그 펀드"', _render_lp_formation({**base, "fund_name_is_legal": None}))
        self.assertIn("결성 총액 5,800억원", _render_lp_formation(base))
        self.assertEqual(_render_lp_formation({**base, "source_url": "javascript:x"}), "")


class GPLPContextSourceTests(unittest.TestCase):
    """GP reads the LP Supabase contract; the retired static export is only a fallback."""

    def test_rpc_request_and_schema_check(self) -> None:
        import json
        from unittest.mock import MagicMock, patch
        from services.gp.src import hydrate_gp_lp_context as module

        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"schemaVersion": "lp-public-notice-context-v1", "reportDate": "2026-11-13", "notices": []}
        ).encode()
        with patch.object(module, "urlopen", return_value=response) as opened:
            payload = module.fetch_context_rpc("https://db.example.co/", "public-key")
        request = opened.call_args.args[0]
        self.assertEqual("https://db.example.co/rest/v1/rpc/lp_public_notice_context", request.full_url)
        self.assertEqual("POST", request.get_method())
        self.assertEqual("public-key", request.get_header("Apikey"))
        self.assertEqual([], payload["notices"])

        response.__enter__.return_value.read.return_value = b"null"
        with patch.object(module, "urlopen", return_value=response), self.assertRaises(module.GPLPContextError):
            module.fetch_context_rpc("https://db.example.co", "public-key")

    def test_main_prefers_supabase_contract_when_configured(self) -> None:
        from unittest.mock import patch
        from services.gp.src import hydrate_gp_lp_context as module

        env = {"SUPABASE_URL": "https://db.example.co", "SUPABASE_PUBLISHABLE_KEY": "k"}
        with patch.dict("os.environ", env, clear=False), \
             patch.object(module, "fetch_context_rpc", return_value={"notices": []}) as rpc, \
             patch.object(module, "fetch_context") as static, \
             patch.object(module, "hydrate_context", return_value={}):
            self.assertEqual(0, module.main(["--db", "x.db"]))
        rpc.assert_called_once_with("https://db.example.co", "k")
        static.assert_not_called()



class ContractReadRetries(unittest.TestCase):
    """A transient network error is retried; the GP deploy step itself is continue-on-error."""

    def test_retries_network_errors_then_succeeds(self) -> None:
        from services.gp.src.hydrate_gp_lp_context import with_retries

        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise OSError("reset")
            return "ok"

        self.assertEqual(with_retries(flaky, delays=(0, 0)), "ok")
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_three_and_does_not_retry_bad_payloads(self) -> None:
        from services.gp.src.hydrate_gp_lp_context import with_retries

        with self.assertRaises(OSError):
            with_retries(lambda: (_ for _ in ()).throw(OSError("down")), delays=(0, 0))
        calls = []

        def invalid():
            calls.append(1)
            raise ValueError("bad payload")

        with self.assertRaises(ValueError):
            with_retries(invalid, delays=(0, 0))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
