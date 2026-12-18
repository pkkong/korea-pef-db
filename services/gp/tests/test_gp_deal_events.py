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

COLUMNS = [
    "deal_candidate_id", "deal_group_id", "gp_id", "gp_name", "event_stage", "stage_basis", "event_date",
    "event_date_basis", "target_name", "stic_side", "vehicle_named_in_source", "fss_fund_id", "amount_krw_100mn",
    "amount_meaning", "amount_is_calculated", "source_grade", "source_url", "verification_status",
    "public_eligible", "notes", "public_note",
]
JOINT = "공개매수자는 현재 다른 펀드 99.8%·스틱 SPV 0.2%, 스틱 SPV는 종결 전 최대주주 예정(공동인수)"


def row(**changes):
    base = {
        "deal_candidate_id": "a-spa", "deal_group_id": "a", "gp_id": "22", "gp_name": "스틱인베스트먼트",
        "event_stage": "계약", "stage_basis": "펀드·비히클 기준(매수인 X)", "event_date": "2026-12-11",
        "event_date_basis": "주식매매계약 체결일", "target_name": "주식회사 대상", "stic_side": "매수",
        "vehicle_named_in_source": "X 유한회사 → Y 주식회사", "fss_fund_id": "18899",
        "amount_krw_100mn": "1257.9", "amount_meaning": "지분 인수가(보통주 1주)", "amount_is_calculated": "false",
        "source_grade": "DART", "source_url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=1",
        "verification_status": "확정", "public_eligible": "true",
        "notes": "검토 메모: 거래종결 전. 선행조건 확인 필요.", "public_note": JOINT,
    }
    base.update(changes)
    return base


def write(folder: Path, name: str, rows, columns=COLUMNS):
    with (folder / name).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def section(rows, fund_names=None):
    return deals.render_deal_section(rows, fund_names or {})


class DealLedgerReadTests(unittest.TestCase):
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

    def test_filings_only_from_their_official_hosts(self):
        kind = "https://kind.krx.co.kr/common/disclsviewer.do?method=search&acptno=20240723000123"
        events = self.read([("deal_candidates_mbk.csv", [
            row(deal_candidate_id="kind", source_grade="KIND", source_url=kind),
            row(deal_candidate_id="kind-wrong-host", source_grade="KIND", source_url="https://kind.example.com/x"),
            row(deal_candidate_id="dart-wrong-host", source_url="https://dart.fss.or.kr.evil.example/x"),
            row(deal_candidate_id="dart-on-kind", source_url=kind),
            row(deal_candidate_id="gp-official", source_grade="GP_OFFICIAL", source_url="https://www.stic.co.kr/news/1"),
        ])])
        self.assertEqual([r["deal_candidate_id"] for r in events["22"]], ["kind", "gp-official"])
        html = section(events["22"][:1])
        self.assertIn(f'href="{kind.replace("&", "&amp;")}" target="_blank" rel="noreferrer" title="KIND 공시 원문">공시 ↗</a>', html)

    def test_indirect_or_fund_level_rows_need_a_public_note(self):
        events = self.read([("deal_candidates_x.csv", [
            row(deal_candidate_id="fund-basis-no-note", public_note="", vehicle_named_in_source="X 주식회사"),
            row(deal_candidate_id="indirect-no-note", public_note="", stage_basis="GP 합계 기준"),
            row(deal_candidate_id="plain-no-note", public_note="", stage_basis="GP 합계 기준",
                vehicle_named_in_source="X 주식회사"),
            row(deal_candidate_id="with-note"),
        ])])
        self.assertEqual([r["deal_candidate_id"] for r in events["22"]], ["plain-no-note", "with-note"])

    def test_ledger_without_required_columns_is_skipped(self):
        events = self.read([("deal_candidates_bad.csv", [row()], [c for c in COLUMNS if c != "public_eligible"])])
        self.assertEqual(events, {})

    def test_ledger_without_public_note_column_keeps_only_rows_that_need_none(self):
        columns = [c for c in COLUMNS if c != "public_note"]
        events = self.read([("deal_candidates_old.csv", [
            row(), row(deal_candidate_id="gp-total", stage_basis="GP 합계 기준", vehicle_named_in_source=""),
        ], columns)])
        self.assertEqual([r["deal_candidate_id"] for r in events["22"]], ["gp-total"])
        self.assertNotIn("gp-deal-note", section(events["22"]))

    def test_repository_ledgers_publish_only_reviewed_rows(self):
        for rows in deals.read_deal_events(ROOT / "data").values():
            for item in rows:
                self.assertEqual((item["public_eligible"], item["verification_status"]), ("true", "확정"))
                self.assertIn(item["source_grade"], deals.SOURCE_LABELS)


class DealAffiliationTests(unittest.TestCase):
    def test_fund_must_belong_to_the_rows_gp(self):
        events = {
            "22": [row(fss_fund_id="326"), row(deal_candidate_id="x", fss_fund_id="18884"),
                   row(deal_candidate_id="no-fund", fss_fund_id="")],
            "12806": [row(deal_candidate_id="b", gp_id="12806", fss_fund_id="18884")],
        }
        pairs = {("326", "22"), ("18899", "22"), ("18884", "12806")}
        kept = deals.keep_affiliated_funds(events, pairs)
        self.assertEqual({k: [r["deal_candidate_id"] for r in v] for k, v in kept.items()},
                         {"22": ["a-spa", "no-fund"], "12806": ["b"]})
        self.assertEqual(deals.keep_affiliated_funds({"22": [row()]}, set()), {})

    def test_gp_official_source_must_be_on_that_gps_own_domain(self):
        events = {"22": [
            row(deal_candidate_id="own", source_grade="GP_OFFICIAL", source_url="https://ir.stic.co.kr/notice/1"),
            row(deal_candidate_id="other-gp", source_grade="GP_OFFICIAL", source_url="https://www.mbkpartnerslp.com/x"),
            row(deal_candidate_id="lookalike", source_grade="GP_OFFICIAL", source_url="https://notstic.co.kr/x"),
            row(deal_candidate_id="dart"),
        ]}
        kept = deals.events_for_profile(events, "22", ["스틱인베스트먼트"], "https://www.stic.co.kr/main/")
        self.assertEqual([r["deal_candidate_id"] for r in kept], ["own", "dart"])
        no_home = deals.events_for_profile(events, "22", ["스틱인베스트먼트"], "")
        self.assertEqual([r["deal_candidate_id"] for r in no_home], ["dart"])

    def test_profile_needs_matching_id_and_name(self):
        events = {"22": [row(), row(deal_candidate_id="x", gp_name="다른 운용사")]}
        kept = deals.events_for_profile(events, "22", ["스틱 인베스트먼트", None])
        self.assertEqual([r["deal_candidate_id"] for r in kept], ["a-spa"])
        self.assertEqual(deals.events_for_profile(events, "23", ["스틱인베스트먼트"]), [])


class DealSectionTests(unittest.TestCase):
    def test_deal_groups_order_basis_amount_fund_and_source(self):
        rows = [
            row(deal_candidate_id="a-tender", event_stage="단계 미확정", event_date="2026-12-14",
                event_date_basis="공개매수신고서 제출일", amount_krw_100mn="1609.1",
                amount_meaning="공개매수 예정 최대 금액 계산값(잔여 주식)", amount_is_calculated="true",
                public_note=JOINT + ". 공개매수 진행 중"),
            row(),
            row(deal_candidate_id="h", deal_group_id="h", target_name="(주)하이브", event_stage="전량회수",
                stic_side="매도", event_date="2021-06-29", event_date_basis="시간외매매 체결일(DART)",
                fss_fund_id="326", vehicle_named_in_source="스틱스페셜시츄에이션사모투자 합자회사",
                amount_krw_100mn="8141.4", amount_meaning="처분 수량 2주 × 처분 단가 3원 계산값(총액 없음)",
                amount_is_calculated="true", public_note="펀드 326 보유분 기준 전량회수"),
        ]
        html = section(rows, {"18899": "스틱오퍼튜니티제삼호사모투자합자회사", "326": "스틱스페셜시츄에이션"})
        self.assertIn('<h2 id="gpDeals">투자·회수</h2>', html)
        self.assertEqual(html.count("<article"), 2)
        self.assertLess(html.index("주식회사 대상"), html.index("(주)하이브"))
        self.assertLess(html.index("2026.12.11"), html.index("2026.12.14"))
        self.assertIn("2026.12.11 주식매매계약 체결 · 지분 인수가 1,258억원", html)
        self.assertIn("공개매수 예정 최대 금액 1,609억원(계산)", html)
        self.assertIn("처분 수량 2주 × 처분 단가 3원 = 8,141억원(계산)", html)
        self.assertIn("2021.06.29 시간외매매 체결 · 전량회수", html)
        self.assertIn('펀드 <a href="/funds.html?fund=326">스틱스페셜시츄에이션</a>', html)
        self.assertIn('펀드 <a href="/funds.html?fund=18899">', html)
        self.assertIn('title="DART 원문">공시 ↗</a>', html)
        self.assertIn("<span class=\"kpef-status\">매도</span>", html)

    def test_joint_purchase_heading_and_notes_shown_once_per_deal(self):
        html = section([row(), row(deal_candidate_id="a-tender", event_date="2026-12-14",
                                   public_note=JOINT + ". 공개매수 진행 중")])
        self.assertIn("<span class=\"kpef-status\">공동 매수</span>", html)
        self.assertEqual(html.count(JOINT), 1)
        self.assertIn('<p class="gp-deal-note">공개매수 진행 중</p>', html)
        self.assertNotIn("검토 메모", html)  # reviewer notes are never shown
        gp_total = section([row(stage_basis="GP 합계 기준", public_note="한국투자PE와 공동")])
        self.assertIn("<span class=\"kpef-status\">매수</span>", gp_total)

    def test_fund_word_only_with_fss_id(self):
        fund_vehicle = section([row(fss_fund_id="", vehicle_named_in_source="스틱한투인프라 사모투자합자회사",
                                    public_note="매수인 지위 이전")])
        rows_only = fund_vehicle[fund_vehicle.index("<article"):]  # the scope line above may say 펀드
        self.assertNotIn("펀드", rows_only)
        self.assertNotIn("금감원 공시 전", fund_vehicle)
        spc = section([row(fss_fund_id="", vehicle_named_in_source="스카이레이크 롱텀 스트래티직인베스트먼트 (주)",
                           public_note="여러 출자자")])
        self.assertIn("투자목적회사 스카이레이크 롱텀 스트래티직인베스트먼트 (주) ·", spc)
        explained = section([row(fss_fund_id="", vehicle_named_in_source="X인베스트먼트3호 주식회사(Y 100%)",
                                 public_note="n")])
        self.assertIn("투자목적회사 X인베스트먼트3호 주식회사 ·", explained)
        indirect = section([row(fss_fund_id="")])  # "A → B": no single vehicle to name
        self.assertNotIn("투자목적회사", indirect[indirect.index("<article"):])
        unknown_fund = section([row(fss_fund_id="99999")], {"18899": "다른 이름"})
        self.assertNotIn("funds.html", unknown_fund)

    def test_won_figure_is_not_repeated_before_the_amount(self):
        html = section([row(amount_krw_100mn="2545.1", amount_meaning="잠정 매매대금 254,514,651,494원(조정 예정)")])
        self.assertIn("잠정 매매대금 2,545억원 ·", html)
        self.assertNotIn("494원", html)

    def test_deal_amounts_keep_eok_precision(self):
        self.assertEqual(deals.deal_amount_label(20700.0), "2조 700억원")
        self.assertEqual(deals.deal_amount_label(14513.6), "1조 4,514억원")
        self.assertEqual(deals.deal_amount_label(20000.0), "2조원")
        self.assertEqual(deals.deal_amount_label(9142.0), "9,142억원")

    def test_basis_said_once_and_vehicle_named_once_per_deal(self):
        vehicle = "하임 주식회사"
        html = section([row(deal_candidate_id=f"v{i}", event_date=f"2026-12-1{i}", fss_fund_id="",
                            vehicle_named_in_source=vehicle, public_note="n") for i in range(3)])
        self.assertEqual(html.count(f"투자목적회사 {vehicle}"), 1)
        self.assertNotIn("(펀드·비히클 기준)", html)
        self.assertEqual(html.count("명의의 공시입니다"), 1)

    def test_no_rows_no_section(self):
        self.assertEqual(section([]), "")


if __name__ == "__main__":
    unittest.main()
