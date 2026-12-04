import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import collect_ktcu_program as ktcu

# Official KTCU detail text (title, date, body) of the reviewed 2021/2023 calls.
ORIGINALS = {
    "44724": {
        "title": "2023년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정 공고",
        "date": "2023-08-11",
        "body": "2023년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정 공고 2023년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정계획을 아래와 같이 공고합니다. 선정 개요 선정 개요 구분 별 선정개요 정보 제공 구분(*) 대형 중형 루키(**) 본회출자규모 1,000억원 1,600억원 400억원 선정 운용사 수 1개사 이내 4개사 이내 2개사 이내 펀드별 결성규모 4,000억원 이상 2,000억원 이상 ~ 4,000억원 미만 500억원 이상 ~ 2,000억원 미만 펀드별 배정금액 1,000억원 이내 400억원 이내 200억원 이내 선정방식 공개모집을 통한 경쟁방식 자료제출마감 2023년 8월 25일(금) 15:00 까지 (*) 운용사가 리그별 조건 고려하여 지원하되 각 리그별 중복신청 불가 (**) 루키 : 공고일 기준 설립 5년 미만 운용사에 한하여 지원 가능 기타 세부내용 : 첨부 참조"
    },
    "44569": {
        "title": "2021년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정 공고",
        "date": "2021-04-30",
        "body": "2021년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정 공고 2021년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사를 다음과 같이 선정하고자 합니다. 1. 선정 개요 선정 개요 구분 별 선정개요 정보 제공 구분 중형 루키(*) 본회출자규모 4,000억원 750억원 선정 운용사 수 5개사 이내 3개사 이내 펀드별 결성규모 2,000억원 이상 750억원 이상 ~ 2,000억원 미만 펀드별 배정금액 선정된 각 펀드 최소결성 규모의 30% 이내 선정된 운용사의 본회 약정 요청액 합계가 총 4,000억원 초과시 모든 운용사 동일 비율로 조정 250억원 이내 선정방식 공개모집을 통한 경쟁방식 자료제출마감 2021년 5월 28일 (금) (*) 루키 : 설립 1년 이상 ~ 5년 이내 운용사 - 기준시점 : 2020년 12월말 기준 2. 선정절차 등 세부내용 : 붙임 참조"
    }
}


def history_notices():
    """Notices as the daily collector re-reads them, built from the registry."""
    registry = json.loads(ktcu.HISTORY_REGISTRY.read_text())
    notices = []
    for recipe in registry["programs"]:
        for source in recipe["sources"]:
            original = ORIGINALS[source["source_id"]]
            quotes = [f["quote"] for f in recipe["facts"] if f["location"] != "body"]
            notices.append({"source_id": source["source_id"],
                            "url": ktcu.BASE + "/PPW-CSB-000101/" + source["source_id"], **original,
                            "sha256": hashlib.sha256(json.dumps([original["title"], original["date"], original["body"]],
                                                                ensure_ascii=False).encode()).hexdigest(),
                            "attachment_hashes": dict(source["attachment_hashes"]),
                            "attachment_texts": {name: "\n".join(quotes) for name in source["attachment_hashes"]}})
    return notices


class KtcuHistoryReviewTest(unittest.TestCase):
    def test_reviewed_domestic_office_pef_calls_are_rebuilt_without_results(self):
        programs, holds = ktcu._history_project(history_notices(), "2026-12-04T09:00:00+00:00")
        self.assertEqual([], holds)
        by_id = {p["id"]: p for p in programs}
        self.assertEqual({"ktcu-2021-pef-blind", "ktcu-2023-pef-blind"}, set(by_id))
        self.assertEqual(475_000_000_000, by_id["ktcu-2021-pef-blind"]["commitment_amount_krw"])
        self.assertEqual(300_000_000_000, by_id["ktcu-2023-pef-blind"]["commitment_amount_krw"])
        self.assertEqual(["대형", "중형", "루키"], [s["name"] for s in by_id["ktcu-2023-pef-blind"]["segments"]])
        for p in programs:
            self.assertEqual("접수 마감", p["status"])
            self.assertEqual("ktcu", p["institution_id"])
            self.assertEqual([], p["selected_gps"])
            self.assertEqual(p["deadline"][:4], p["events"][0]["date"][:4])

    def test_changed_original_file_or_quote_holds_only_that_program(self):
        for change in [lambda n: n.update(body=n["body"] + " 정정"),
                       lambda n: n["attachment_hashes"].update({next(iter(n["attachment_hashes"])): "0" * 64}),
                       lambda n: n.update(attachment_texts={k: v.replace("사무소의 소재지가 국내인 운용사", "")
                                                           for k, v in n["attachment_texts"].items()})]:
            notices = history_notices()
            change(next(n for n in notices if n["source_id"] == "44724"))
            programs, holds = ktcu._history_project(notices, "2026-12-04T09:00:00+00:00")
            self.assertEqual(["ktcu-2021-pef-blind"], [p["id"] for p in programs])
            self.assertEqual(["ktcu-2023-pef-blind"], [h["program_id"] for h in holds])

    def test_domestic_office_basis_is_required_by_the_review(self):
        registry = json.loads(ktcu.HISTORY_REGISTRY.read_text())
        for recipe in registry["programs"]:
            recipe["facts"] = [f for f in recipe["facts"] if f["field"] != "domestic_office"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.json"
            path.write_text(json.dumps(registry, ensure_ascii=False))
            with patch.object(ktcu, "HISTORY_REGISTRY", path):
                programs, holds = ktcu._history_project(history_notices(), "2026-12-04T09:00:00+00:00")
        self.assertEqual([], programs)
        self.assertEqual(2, len(holds))

    def test_past_notice_read_failure_does_not_stop_the_current_program(self):
        seed = next(p for p in json.loads((ktcu.ROOT / "data/lp_programs_pilot.json").read_text())["programs"]
                    if p["id"] == ktcu.PROGRAM_ID)
        def fetch(url):
            if "?" in url:
                return b"listing"
            if url.endswith("/44569") or url.endswith("/44724"):
                raise ConnectionError("refused")
            return b"detail"
        current = {"source_id": "61742", "url": ktcu.BASE + "/PPW-CSB-000101/61742", "title": "t", "date": "2026-09-04",
                   "body": "b", "sha256": "a" * 64, "attachments": []}
        with patch.object(ktcu, "parse_rows", return_value=[]), patch.object(ktcu, "last_page", return_value=1), \
                patch.object(ktcu, "parse_notice", return_value=current), \
                patch.object(ktcu, "project", return_value=([], [])):
            result = ktcu.collect(seed, "2026-12-04T09:00:00+00:00", fetch)
        self.assertEqual(["61742"], [n["source_id"] for n in result["notices"]])
        self.assertEqual({"44569", "44724"}, {h["source_id"] for h in result["holds"] if "과거" in h["reason"]})


if __name__ == "__main__":
    unittest.main()
