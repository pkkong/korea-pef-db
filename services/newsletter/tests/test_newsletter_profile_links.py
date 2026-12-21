"""Brief -> LP·GP profile and LP program links (E-3).

Reference case: 공무원연금공단 2024년 국내 사모대체 블라인드펀드(PEF).
Official originals (checked 2026-12-11):
- 모집 공고 2024-05-21 https://www.geps.or.kr/notiCommunication_notice_center/34171
  (1,400억원 이내, 대형 2·중형 2개사 이내, 접수 2024-06-03 16:00)
- 선정 결과 2024-06-28 https://www.geps.or.kr/notiCommunication_notice_center/34573
  (대형: 아이엠엠프라이빗에쿼티·엠비케이파트너스, 중형: 프랙시스캐피탈파트너스·프리미어파트너스)
Published LP detail: https://kpef-lp.vercel.app/program-geps-2024-a055fa44d647e750.html
Its name has only words every program shares, so it is never linked. The rules
for a program link are tested with a made-up program, 미래소재 전환펀드.
"""
from __future__ import annotations

import unittest

from services.newsletter.src import newsletter_entity_tags as tags

LP = "https://kpef-lp.vercel.app"
GP = "https://kpef-gp.vercel.app"
GEPS_2024 = "geps-2024-a055fa44d647e750"
GEPS_2024_SELECTED = ["아이엠엠프라이빗에쿼티", "엠비케이파트너스", "프랙시스캐피탈파트너스", "프리미어파트너스"]


def card(name: str, gp_id: str = "", active: bool = True) -> str:
    return (
        f'<article class="gp-card" data-url="{f"gp-{gp_id}.html" if gp_id else ""}" '
        f'data-active="{1 if active else 0}" data-name="{name}"><h2>{name}</h2></article>'
    )


DIRECTORY = "".join(
    [
        card("아이엠엠프라이빗에쿼티", "9"),
        card("아이엠엠인베스트먼트", "41"),
        card("아이엠엠크레딧앤솔루션", "17237"),
        card("엠비케이파트너스", "2"),
        card("프랙시스캐피탈파트너스", "165"),
        card("프리미어파트너스", "283"),
        # Two published profiles under one public name: a tag, never a link.
        card("동명파트너스", "501"),
        card("동명파트너스", "502"),
    ]
)


def program(program_id, code, name, stages, selected=(), scope="PE", year=""):
    return {
        "id": program_id,
        "lpCode": code,
        "lpName": "",
        "title": name,
        "programName": name,
        "year": year,
        "url": f"{LP}/program-{program_id}.html",
        "assetScope": scope,
        "stages": [{"stage": stage, "date": day, "type": stage} for stage, day in stages],
        "selectedGpNames": list(selected),
    }


NAMED_2024 = "geps-2024-named00000000000"
NAMED = "2024년 미래소재 전환펀드"
GEPS_PROGRAMS = [
    program(
        NAMED_2024, "geps", NAMED,
        [("recruitment", "2024-05-21"), ("selection", "2024-06-28")], GEPS_2024_SELECTED,
    ),
    program(
        "geps-2025-named00000000000", "geps", "2025년 미래소재 전환펀드",
        [("recruitment", "2025-05-20"), ("selection", "2025-06-27")], ["엠비케이파트너스"],
    ),
    program(
        GEPS_2024, "geps", "2024년 국내 사모대체 블라인드펀드(PEF)",
        [("recruitment", "2024-05-21"), ("recruitment", "2024-06-03"), ("selection", "2024-06-28")],
        GEPS_2024_SELECTED,
    ),
    program(
        "geps-2025-0000000000000000", "geps", "2025년 국내 사모대체 블라인드펀드(PEF)",
        [("recruitment", "2025-05-20"), ("selection", "2025-06-27")],
        ["엠비케이파트너스"],
    ),
    program(
        "nps-2024-0000000000000000", "nps", "2024년 국내 PE 위탁운용사 선정",
        [("recruitment", "2024-05-21"), ("selection", "2024-06-28")],
        ["아이엠엠프라이빗에쿼티"],
    ),
]


def lp_context(programs=GEPS_PROGRAMS, extra=None) -> dict:
    payload = {
        "schemaVersion": tags.LP_CONTEXT_VERSION,
        "reportDate": "2026-12-11",
        "notices": [],
        "programs": programs,
        "institutions": [{"lpCode": code} for code in ("geps", "nps", "kdb")],
    }
    payload.update(extra or {})
    return payload


def catalog(context=None, directory=DIRECTORY) -> tags.TagCatalog:
    return tags.load_catalog(
        fetch_gp_html=lambda: directory,
        fetch_lp_context=lambda: context if context is not None else lp_context(),
    )


class GepsProgramLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = catalog()

    def tag(self, title: str, report_date: str, summary: str = "") -> dict:
        return tags.tag_text(title, summary, self.catalog, report_date)

    def test_selection_article_links_profiles_and_the_official_result(self) -> None:
        result = self.tag(
            "공무원연금, 국내 PE 위탁운용사로 IMM PE·MBK파트너스 등 4곳 선정",
            "2024-06-28",
            "프랙시스캐피탈파트너스와 프리미어파트너스는 중형리그에서 낙점됐다.",
        )
        self.assertEqual(result["lpProfileLinks"], [{"code": "geps", "name": "공무원연금공단", "url": f"{LP}/institution-geps.html"}])
        self.assertEqual(
            [link["url"] for link in result["gpProfileLinks"]],
            [f"{GP}/gp-9.html", f"{GP}/gp-2.html", f"{GP}/gp-165.html", f"{GP}/gp-283.html"],
        )
        # Institution, stage and date fit, but nothing names the program.
        self.assertEqual(result["programLinks"], [])

    def test_article_naming_the_program_links_its_official_result(self) -> None:
        result = self.tag("공무원연금, 미래소재 전환펀드 위탁운용사로 IMM PE·MBK파트너스 등 4곳 선정", "2024-06-28")
        self.assertEqual(
            result["programLinks"],
            [{"id": NAMED_2024, "code": "geps", "name": NAMED, "stage": "선정 결과",
              "url": f"{LP}/program-{NAMED_2024}.html"}],
        )

    def test_name_in_the_summary_also_counts(self) -> None:
        result = self.tag("공무원연금, PE 위탁운용사 4곳 선정", "2024-06-28", "미래소재 전환펀드를 맡는다.")
        self.assertEqual([l["id"] for l in result["programLinks"]], [NAMED_2024])

    def test_part_of_the_name_or_a_generic_name_is_not_enough(self) -> None:
        for title in ("공무원연금, 미래소재 분야 위탁운용사 4곳 선정", "공무원연금, 국내 PE 위탁운용사 4곳 선정",
                      "공무원연금, 2024년 국내 사모대체 블라인드펀드(PEF) 위탁운용사 4곳 선정"):
            with self.subTest(title=title):
                self.assertEqual(self.tag(title, "2024-06-28")["programLinks"], [])

    def test_recruitment_article_links_the_recruitment_stage(self) -> None:
        result = self.tag("공무원연금, 1400억 규모 미래소재 전환펀드 위탁운용사 선정 공고", "2024-05-22")
        self.assertEqual([(l["id"], l["stage"]) for l in result["programLinks"]], [(NAMED_2024, "모집 공고")])

    def test_same_wording_a_year_later_links_the_later_program(self) -> None:
        result = self.tag("공무원연금, 미래소재 전환펀드 위탁운용사 MBK파트너스 선정", "2025-06-30")
        self.assertEqual([l["id"] for l in result["programLinks"]], ["geps-2025-named00000000000"])

    def test_written_year_must_match_the_program(self) -> None:
        result = self.tag("공무원연금, 2023년 미래소재 전환펀드 위탁운용사 4곳 선정", "2024-06-28")
        self.assertEqual(result["programLinks"], [])
        self.assertEqual([l["code"] for l in result["lpProfileLinks"]], ["geps"])

    def test_article_far_from_any_official_stage_gets_no_program(self) -> None:
        self.assertEqual(self.tag("공무원연금, 미래소재 전환펀드 위탁운용사 4곳 선정", "2024-09-10")["programLinks"], [])

    def test_two_lps_in_one_article_link_profiles_but_no_program(self) -> None:
        result = self.tag("국민연금·공무원연금, 미래소재 전환펀드 위탁운용사 선정 결과 발표", "2024-06-28")
        self.assertEqual({l["code"] for l in result["lpProfileLinks"]}, {"geps", "nps"})
        self.assertEqual(result["programLinks"], [])

    def test_selected_manager_conflict_blocks_the_result_link(self) -> None:
        # IMM인베스트먼트 is a different manager from the selected IMM PE.
        result = self.tag("공무원연금, 미래소재 전환펀드 PE 위탁운용사로 IMM인베스트먼트 선정", "2024-06-28")
        self.assertEqual([l["url"] for l in result["gpProfileLinks"]], [f"{GP}/gp-41.html"])
        self.assertEqual(result["programLinks"], [])

    def test_bare_brand_is_not_resolved_to_a_manager(self) -> None:
        result = self.tag("IMM, 공무원연금 출자사업 앞두고 펀드레이징", "2024-05-22")
        self.assertEqual(result["gpNames"], [])
        self.assertEqual(result["gpProfileLinks"], [])

    def test_credit_article_does_not_link_an_equity_program(self) -> None:
        result = self.tag("공무원연금, 미래소재 전환펀드 크레딧 위탁운용사 선정", "2024-06-28")
        self.assertEqual(result["programLinks"], [])

    def test_policy_article_without_mandate_words_gets_no_program(self) -> None:
        result = self.tag("공무원연금, 대체투자 비중 확대 검토", "2024-06-28")
        self.assertEqual(result["programLinks"], [])
        self.assertEqual([l["code"] for l in result["lpProfileLinks"]], ["geps"])


class AmbiguityAndPages(unittest.TestCase):
    def test_shared_public_name_is_tagged_without_a_link(self) -> None:
        result = tags.tag_text("동명파트너스, PE 블라인드펀드 결성", "", catalog(), "2024-06-28")
        self.assertEqual(result["gpNames"], ["동명파트너스"])
        self.assertEqual(result["gpProfileLinks"], [])

    def test_two_programs_in_the_same_window_link_neither(self) -> None:
        twin = program(
            "geps-2024-twin000000000000", "geps", f"{NAMED} 2차",
            [("selection", "2024-06-27")], GEPS_2024_SELECTED,
        )
        both = catalog(lp_context([*GEPS_PROGRAMS, twin]))
        result = tags.tag_text("공무원연금, 미래소재 전환펀드 위탁운용사 IMM PE 선정", "", both, "2024-06-28")
        self.assertEqual(result["programLinks"], [])

    def test_a_different_round_is_not_linked(self) -> None:
        second = program("geps-2024-round2", "geps", f"{NAMED} 2차", [("selection", "2024-06-28")], GEPS_2024_SELECTED)
        only = catalog(lp_context([second]))
        for written, linked in (("2차", 1), ("3차", 0)):
            result = tags.tag_text(f"공무원연금, 미래소재 전환펀드 {written} 위탁운용사 선정", "", only, "2024-06-28")
            self.assertEqual(len(result["programLinks"]), linked, written)

    def test_institution_without_lp_page_gets_no_link(self) -> None:
        result = tags.tag_text("한국교직원공제회, PE 위탁운용사 선정", "", catalog(), "2024-06-28")
        self.assertEqual(result["lpNames"], ["한국교직원공제회"])
        self.assertEqual(result["lpProfileLinks"], [])
        self.assertEqual(result["programLinks"], [])

    def test_context_without_program_rows_uses_official_selection_notices(self) -> None:
        notices_only = {
            "schemaVersion": tags.LP_CONTEXT_VERSION,
            "notices": [{
                "noticeId": GEPS_2024, "lpCode": "geps", "lpName": "공무원연금공단",
                "title": NAMED, "programName": NAMED,
                "eventDate": "2024-06-28", "announcedDate": "2024-05-21", "assetClass": "PE",
                "selectedGpNames": GEPS_2024_SELECTED,
            }],
        }
        result = tags.tag_text("공무원연금, 미래소재 전환펀드 위탁운용사 IMM PE 등 4곳 선정", "", catalog(notices_only), "2024-06-28")
        self.assertEqual([l["id"] for l in result["programLinks"]], [GEPS_2024])
        self.assertEqual([l["code"] for l in result["lpProfileLinks"]], ["geps"])


class LinkFailureIsolation(unittest.TestCase):
    ENTRY = {"reportDate": "2024-06-28", "articles": [
        {"title": "공무원연금, 미래소재 전환펀드 위탁운용사로 IMM PE 등 4곳 선정", "url": "https://news.example/geps"}]}

    def test_lp_context_outage_keeps_previous_links_and_tags_the_rest(self) -> None:
        good, report = tags.tag_archive_entries([self.ENTRY], catalog())
        self.assertEqual(report["program_links"], 1)

        def down() -> dict:
            raise OSError("down")

        outage = tags.load_catalog(fetch_gp_html=lambda: DIRECTORY, fetch_lp_context=down)
        self.assertTrue(outage.status["LP_LINKS"].startswith("unavailable"))
        kept, _ = tags.tag_archive_entries([self.ENTRY], outage, good)
        article = kept[0]["articles"][0]
        self.assertEqual(article["programLinks"], good[0]["articles"][0]["programLinks"])
        self.assertEqual(article["lpProfileLinks"], good[0]["articles"][0]["lpProfileLinks"])
        self.assertEqual([l["id"] for l in article["gpProfileLinks"]], ["9"])

    def test_no_previous_links_means_plain_tags(self) -> None:
        outage = tags.load_catalog(fetch_gp_html=lambda: DIRECTORY, fetch_lp_context=lambda: {"schemaVersion": "other"})
        tagged, _ = tags.tag_archive_entries([self.ENTRY], outage)
        article = tagged[0]["articles"][0]
        self.assertEqual(article["lpNames"], ["공무원연금공단"])
        self.assertEqual(article["lpProfileLinks"], [])
        self.assertEqual(article["programLinks"], [])

    def test_archive_order_and_urls_are_unchanged(self) -> None:
        entries = [{"reportDate": "2024-06-28", "articles": [
            {"title": f"기사 {i}", "url": f"https://news.example/{i}", "rank": i} for i in range(5)]}]
        tagged, _ = tags.tag_archive_entries(entries, catalog())
        self.assertEqual([(a["url"], a["rank"]) for a in tagged[0]["articles"]],
                         [(a["url"], a["rank"]) for a in entries[0]["articles"]])


if __name__ == "__main__":
    unittest.main()
