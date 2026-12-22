"""Brief LP links keep working from the public LP directory while the DB read fails."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

from services.newsletter.src import enrich_archive_profile_links as enrich
from services.newsletter.src import newsletter_entity_tags as tags

LP = "https://kpef-lp.vercel.app"
PUBLISHED = {
    "ibk": "IBK기업은행", "kgrowth": "한국성장금융", "kexim": "한국수출입은행", "kamco": "한국자산관리공사",
    "moel_eif": "고용보험기금", "koreapost": "우정사업본부", "pck_pension": "총회연금재단", "kfinco": "전문건설공제조합",
    "ktcu": "한국교직원공제회", "sema": "과학기술인공제회", "mmaa": "군인공제회", "kdb": "한국산업은행",
    "kbiz": "중소기업중앙회", "pmaa": "경찰공제회", "poba": "대한지방행정공제회", "nps": "국민연금기금",
}


def page(rows: dict[str, str]) -> str:
    return '<a href="institution-gp-matrix.html">운용사</a><table><tbody>' + "".join(
        f'<tr data-search="{name}"><td class="inst-name"><a href="institution-{code}.html"><span class="lp-mark">'
        f'<span>표</span></span><span><b>{name}</b><small>공제회</small></span></a></td></tr>' for code, name in rows.items()
    ) + "</tbody></table>"


class Response:
    def __init__(self, body: str, headers: dict[str, str]):
        self.body, self.headers = body.encode("utf-8"), headers

    def read(self) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def catalog(rows=PUBLISHED) -> tags.TagCatalog:
    return tags.load_catalog(
        fetch_gp_html=lambda: (_ for _ in ()).throw(LookupError("not_used")),
        fetch_lp_context=lambda: tags.parse_lp_directory(page(rows)),
    )


def issue(title: str, **fields) -> list[dict]:
    return [{"reportDate": "2026-12-15", "articles": [
        {"url": "https://news.example/1", "title": title, "summaryText": "", "summaryLines": [], **fields}]}]


class LpDirectoryFallbackTests(unittest.TestCase):
    def test_public_directory_is_used_when_the_database_read_fails(self):
        with mock.patch.object(tags, "fetch_lp_public_context", side_effect=OSError("HTTP 402")), \
             mock.patch.object(tags, "urlopen", return_value=Response(page(PUBLISHED), {"X-LP-Run": "r"})) as opened:
            payload = tags.fetch_lp_link_context()
        self.assertTrue(opened.call_args[0][0].full_url.endswith("/institution-directory.html"))
        self.assertEqual({row["lpCode"] for row in payload["institutions"]}, set(PUBLISHED))

    def test_unusable_pages_keep_the_original_error(self):
        short = page(dict(list(PUBLISHED.items())[:3]))
        for response in (Response(page(PUBLISHED), {}), Response(short, {"X-LP-Run": "r"})):
            with mock.patch.object(tags, "fetch_lp_public_context", side_effect=OSError("HTTP 402")), \
                 mock.patch.object(tags, "pinned_lp_directory", side_effect=LookupError("no_pin")), \
                 mock.patch.object(tags, "urlopen", return_value=response):
                with self.assertRaisesRegex(OSError, "402"):
                    tags.fetch_lp_link_context()

    def test_builds_without_credentials_stay_offline(self):
        with mock.patch.object(tags, "fetch_lp_public_context", side_effect=LookupError("no_credentials")), \
             mock.patch.object(tags, "urlopen") as opened:
            with self.assertRaisesRegex(LookupError, "no_credentials"):
                tags.fetch_lp_link_context()
        opened.assert_not_called()

    def test_article_institutions_link_to_their_own_pages_only(self):
        entries, _ = tags.tag_archive_entries(issue("국민연금·교직원공제회 5900억 베팅…한국투자공사는 불참"), catalog())
        article = entries[0]["articles"][0]
        self.assertEqual([(l["code"], l["url"]) for l in article["lpProfileLinks"]],
                         [("nps", f"{LP}/institution-nps.html"), ("ktcu", f"{LP}/institution-ktcu.html")])
        self.assertIn("한국투자공사", article["lpNames"])  # no page: stays a plain name

    def test_a_page_showing_another_name_is_not_linked(self):
        entries, _ = tags.tag_archive_entries(issue("교직원공제회 출자"), catalog({**PUBLISHED, "ktcu": "다른공제회"}))
        self.assertEqual(entries[0]["articles"][0]["lpNames"], ["한국교직원공제회"])
        self.assertEqual(entries[0]["articles"][0]["lpProfileLinks"], [])

    def test_directory_never_adds_or_drops_program_links(self):
        kept = [{"id": "p", "code": "ktcu", "name": "2026 블라인드 PEF", "stage": "모집 공고", "url": f"{LP}/program-p.html"}]
        for before in ([], kept):
            source = issue("교직원공제회, 2026년 블라인드 PEF 위탁운용사 선정 공고", programLinks=before)
            entries, report = tags.tag_archive_entries(source, catalog(), source)
            self.assertEqual(entries[0]["articles"][0]["programLinks"], before)
        self.assertEqual(report["status"]["LP_PROGRAMS"], "unavailable:public_directory")

    def test_lp_outage_keeps_previous_links(self):
        down = tags.load_catalog(fetch_gp_html=lambda: "", fetch_lp_context=lambda: (_ for _ in ()).throw(OSError("down")))
        links = [{"code": "ktcu", "name": "한국교직원공제회", "url": f"{LP}/institution-ktcu.html"}]
        source = issue("교직원공제회 출자", lpProfileLinks=links)
        entries, _ = tags.tag_archive_entries(source, down, source)
        self.assertEqual(entries[0]["articles"][0]["lpProfileLinks"], links)


class ArchiveLpRepairTests(unittest.TestCase):
    def test_only_shown_names_get_lp_links_and_nothing_else_changes(self):
        archive = issue("교직원공제회·군인공제회 출자", gpNames=[], lpNames=["한국교직원공제회"], lpProfileLinks=[], programLinks=[])
        after, counts = enrich.enrich(copy.deepcopy(archive), None, "", tags.parse_lp_directory(page(PUBLISHED)), LP)
        article = after[0]["articles"][0]
        self.assertEqual(article["lpProfileLinks"],
                         [{"code": "ktcu", "name": "한국교직원공제회", "url": f"{LP}/institution-ktcu.html"}])
        self.assertEqual({k: v for k, v in article.items() if k != "lpProfileLinks"},
                         {k: v for k, v in archive[0]["articles"][0].items() if k != "lpProfileLinks"})
        self.assertEqual((counts["lp_linked_articles"], counts["lp_links"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
