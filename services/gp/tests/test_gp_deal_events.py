"""투자·회수 on GP profiles: verified ledger rows only, grouped by deal."""
from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.gp.src import gp_deal_events as deals  # noqa: E402
from services.gp.src.gp_fund_directory import amount_label  # noqa: E402

COLUMNS = [
    "deal_candidate_id", "deal_group_id", "gp_id", "gp_name", "event_stage", "stage_basis", "event_date",
    "event_date_basis", "target_name", "stic_side", "vehicle_named_in_source", "fss_fund_id", "amount_krw_100mn",
    "amount_meaning", "amount_is_calculated", "source_grade", "source_url", "verification_status",
    "public_eligible", "notes", "public_note",
]


def row(**changes):
    base = {
        "deal_candidate_id": "a-spa", "deal_group_id": "a", "gp_id": "22", "gp_name": "스틱인베스트먼트",
        "event_stage": "계약", "stage_basis": "펀드·비히클 기준(매수인 X)", "event_date": "2026-12-11",
        "event_date_basis": "주식매매계약 체결일", "target_name": "주식회사 대상", "stic_side": "매수",
        "vehicle_named_in_source": "X 유한회사 → Y 주식회사", "fss_fund_id": "18899",
        "amount_krw_100mn": "1257.9", "amount_meaning": "지분 인수가(보통주 1주)", "amount_is_calculated": "false",
        "source_grade": "DART", "source_url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=1",
        "verification_status": "확정", "public_eligible": "true",
        "notes": "공개매수자는 현재 다른 펀드 99.8%·스틱 SPV 0.2%(공동인수). 거래종결 전.",
        "public_note": "",
    }
    base.update(changes)
    return base


def write(folder: Path, name: str, rows, columns=COLUMNS):
    with (folder / name).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


class DealEventTests(unittest.TestCase):
    def read(self, files):
        with tempfile.TemporaryDirectory() as folder:
            for name, rows, *columns in files:
                write(Path(folder), name, rows, *columns)
            return deals.read_deal_events(Path(folder))

    def test_only_verified_official_rows_are_kept_from_every_ledger(self):
        events = self.read([
            ("deal_candidates_stic.csv", [
                row(),
                row(deal_candidate_id="press", verification_status="보도만", public_eligible="false",
                    source_grade="PRESS"),
                row(deal_candidate_id="not-eligible", public_eligible="false"),
                row(deal_candidate_id="press-grade", source_grade="PRESS"),
                row(deal_candidate_id="http", source_url="http://dart.fss.or.kr/x"),
                row(),  # duplicate id
            ]),
            ("deal_candidates_skylake.csv", [row(deal_candidate_id="b", gp_id="12806", gp_name="스카이레이크에쿼티파트너스")]),
            ("other.csv", [row(deal_candidate_id="ignored")]),
        ])
        self.assertEqual({k: [r["deal_candidate_id"] for r in v] for k, v in events.items()},
                         {"22": ["a-spa"], "12806": ["b"]})

    def test_ledger_without_required_columns_is_skipped(self):
        events = self.read([("deal_candidates_bad.csv", [row()], [c for c in COLUMNS if c != "public_eligible"])])
        self.assertEqual(events, {})

    def test_profile_needs_matching_id_and_name(self):
        events = {"22": [row(), row(deal_candidate_id="x", gp_name="다른 운용사")]}
        kept = deals.events_for_profile(events, "22", ["스틱 인베스트먼트", None])
        self.assertEqual([r["deal_candidate_id"] for r in kept], ["a-spa"])
        self.assertEqual(deals.events_for_profile(events, "23", ["스틱인베스트먼트"]), [])

    def test_section_groups_a_deal_and_states_basis_amount_fund_and_source(self):
        rows = [
            row(deal_candidate_id="a-tender", event_stage="단계 미확정", event_date="2026-12-14",
                public_note="Miri 펀드와 공동인수: 스틱 SPV는 종결 전 최대주주 예정",
                event_date_basis="공개매수신고서 제출일", amount_krw_100mn="1609.1",
                amount_meaning="공개매수 예정 최대 금액 계산값(잔여 주식)", amount_is_calculated="true"),
            row(),
            row(deal_candidate_id="h", deal_group_id="h", target_name="(주)하이브", event_stage="전량회수", stic_side="매도",
                event_date="2021-06-29", event_date_basis="시간외매매 체결일(DART)", fss_fund_id="326",
                amount_krw_100mn="8141.4", amount_meaning="처분 수량 2주 × 처분 단가 3원 계산값(총액 없음)",
                amount_is_calculated="true", notes="펀드 보유분은 0주."),
            row(deal_candidate_id="s", deal_group_id="s", target_name="에스케이멀티유틸리티(주)", fss_fund_id="", event_date="2026-04-03",
                vehicle_named_in_source="스틱한투인프라 사모투자합자회사", stage_basis="GP 합계 기준",
                public_note="한국투자PE와 공동"),
        ]
        html = deals.render_deal_section(rows, {"18899": "스틱오퍼튜니티제삼호사모투자합자회사",
                                                "326": "스틱스페셜시츄에이션"}, amount_label)
        self.assertIn('<h2 id="gpDeals">투자·회수</h2>', html)
        self.assertEqual(html.count("<article"), 3)
        self.assertLess(html.index("주식회사 대상"), html.index("에스케이멀티유틸리티(주)"))
        self.assertLess(html.index("에스케이멀티유틸리티(주)"), html.index("(주)하이브"))
        self.assertIn("2026.12.11 주식매매계약 체결 · 계약(펀드·비히클 기준) · 지분 인수가 1,258억원", html)
        self.assertLess(html.index("2026.12.11"), html.index("2026.12.14"))
        self.assertIn("공개매수 예정 최대 금액 1,609억원(계산)", html)
        self.assertIn("처분 수량 2주 × 처분 단가 3원 = 8,141억원(계산)", html)
        self.assertIn("2021.06.29 시간외매매 체결 · 전량회수(펀드·비히클 기준)", html)
        self.assertIn('펀드 <a href="/funds.html?q=%EC%8A%A4%ED%8B%B1%EC%8A%A4%ED%8E%98%EC%85%9C%EC%8B%9C%EC%B8%84'
                      '%EC%97%90%EC%9D%B4%EC%85%98&amp;state=">스틱스페셜시츄에이션</a>', html)
        self.assertIn("펀드 스틱한투인프라 사모투자합자회사(금감원 공시 전)", html)
        self.assertIn("2026.04.03 주식매매계약 체결 · 계약 · ", html)  # GP-total basis: no fund-basis label
        self.assertIn('>DART 원문 ↗</a>', html)
        self.assertEqual(html.count('class="gp-deal-note"'), 2)
        self.assertIn('<p class="gp-deal-note">Miri 펀드와 공동인수: 스틱 SPV는 종결 전 최대주주 예정</p>', html)
        self.assertNotIn("99.8%", html)  # reviewer notes are never shown
        self.assertNotIn("거래종결 전", html)
        self.assertEqual(html.count("<span>공동 매수</span>"), 1)  # fund-basis deal with a joint public note
        self.assertEqual(html.count("<span>매수</span>"), 1)  # GP-total basis keeps the plain label
        self.assertIn("<span>매도</span>", html)

    def test_without_public_note_nothing_is_inferred_from_notes(self):
        html = deals.render_deal_section([row()], {}, amount_label)
        self.assertNotIn("gp-deal-note", html)
        self.assertIn("<span>매수</span>", html)
        self.assertNotIn("공동", html)

    def test_ledger_without_public_note_column_still_reads(self):
        events = self.read([("deal_candidates_old.csv", [row()], [c for c in COLUMNS if c != "public_note"])])
        self.assertEqual([r["deal_candidate_id"] for r in events["22"]], ["a-spa"])
        self.assertNotIn("gp-deal-note", deals.render_deal_section(events["22"], {}, amount_label))

    def test_no_rows_no_section(self):
        self.assertEqual(deals.render_deal_section([], {}, amount_label), "")

    def test_repository_ledgers_publish_only_reviewed_rows(self):
        events = deals.read_deal_events(ROOT / "data")
        for rows in events.values():
            for item in rows:
                self.assertEqual((item["public_eligible"], item["verification_status"]), ("true", "확정"))
                self.assertIn(item["source_grade"], deals.SOURCE_LABELS)


if __name__ == "__main__":
    unittest.main()
