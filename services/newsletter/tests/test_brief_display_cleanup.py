"""Brief design pass 2: Korean section names, readable publisher marks, quiet rows."""
from __future__ import annotations

import unittest

from services.newsletter.src import brand_assets
from services.newsletter.src.newsletter_renderer import (
    PUBLISHER_BADGES, clean_summary_line_values, is_byline_only, refresh_archive_article_assets,
)
from services.shared.web.service_assets import service_css, service_js

MONOGRAM_SOURCES = {
    "더벨": ("https://www.thebell.co.kr/free/content/ArticleView.asp?key=1", "더벨"),
    "인베스트조선": ("https://www.investchosun.com/site/data/html_dir/2026/12/17/1.html", "인베"),
    "연합인포맥스": ("https://news.einfomax.co.kr/news/articleView.html?idxno=1", "인포"),
    "블로터": ("https://www.bloter.net/news/articleView.html?idxno=1", "블로터"),
    "아시아경제": ("https://view.asiae.co.kr/article/1", "아경"),
}


class PublisherMarkTests(unittest.TestCase):
    def test_unreadable_wordmarks_become_monograms(self):
        for source, (url, badge) in MONOGRAM_SOURCES.items():
            with self.subTest(source=source):
                self.assertEqual(brand_assets.brand_logo_url(url, source), "")
                self.assertEqual(brand_assets.brand_style_string(url, source), "")
                self.assertEqual(PUBLISHER_BADGES[source], badge)

    def test_money_today_uses_its_symbol(self):
        url = brand_assets.brand_logo_url("https://www.mt.co.kr/stock/2026/12/17/1", "머니투데이")
        self.assertTrue(url.endswith("favicon-180.ico") or url.startswith("assets/brand-marks/mt.co.kr"), url)

    def test_past_issues_drop_a_replaced_logo(self):
        url, _ = MONOGRAM_SOURCES["더벨"]
        stale = {"url": url, "source": "더벨", "sourceBadge": "더",
                 "sourceIconUrl": "https://image.thebell.co.kr/thebell10/img/2020/top-logo.png",
                 "sourceIconStyle": "--logo-img-width: 31px;"}
        [article] = refresh_archive_article_assets([stale])
        self.assertEqual((article["sourceIconUrl"], article["sourceIconStyle"], article["sourceBadge"]), ("", "", "더벨"))

    def test_unknown_publisher_keeps_stored_values(self):
        stored = {"url": "https://unknown.example/a", "source": "모르는매체", "sourceIconUrl": "x.png"}
        self.assertEqual(refresh_archive_article_assets([stored])[0]["sourceIconUrl"], "x.png")


class BylineTests(unittest.TestCase):
    def test_writer_only_lines_are_not_a_summary(self):
        for line in ("이태호 마켓인사이트부장", "배경민 기자", "이태호 한국경제 기자", "홍길동 논설위원"):
            with self.subTest(line=line):
                self.assertTrue(is_byline_only(line))
        for line in ("이태호 부장은 매각이 늦어질 것으로 봤다", "영업 부장", "공정위 경영정책국장이 심사를 맡는다",
                     "국민연금 싱가포르 사무소"):
            with self.subTest(line=line):
                self.assertFalse(is_byline_only(line))

    def test_new_and_past_issues_drop_the_line(self):
        lines = ["사모펀드가 인수 뒤 매출을 두 배로 늘렸다", "이태호 마켓인사이트부장"]
        self.assertEqual(clean_summary_line_values(lines, "제목"), lines[:1])
        [article] = refresh_archive_article_assets([{"url": "", "source": "한국경제", "summaryLines": lines}])
        self.assertEqual(article["summaryLines"], lines[:1])


class BriefScriptTests(unittest.TestCase):
    def test_section_keys_get_korean_names_on_screen(self):
        script = service_js()
        self.assertIn('"AI & PE": "AI·PE", "Deal": "거래", "LP": "출자", "GP": "운용사", "Market": "시장"', script)
        self.assertIn("title.textContent = sectionLabel(section);", script)

    def test_search_is_newest_first_and_hides_the_date_control(self):
        script = service_js()
        self.assertIn('String(b.reportDate || "").localeCompare(String(a.reportDate || ""))', script)
        self.assertIn("dateControl.hidden = Boolean(queryText());", script)
        self.assertIn(".date-control[hidden] { display: none; }", service_css())

    def test_article_count_line_does_not_repeat_the_date(self):
        script = service_js()
        self.assertIn("resultSummary.textContent = `기사 ${formatCount(activeCount)}건`;", script)
        self.assertNotIn("${visibleDate} · ", script)

    def test_publisher_letters_stay_until_the_logo_loads(self):
        script = service_js()
        self.assertIn('icon.addEventListener("load", () => {', script)
        # A hidden lazy image never loads, so the publisher logo must not be lazy.
        self.assertNotIn('icon.loading = "lazy"', script)

    def test_summary_cleanup_is_display_only(self):
        script = service_js()
        self.assertIn("const displaySummary = (article) =>", script)
        self.assertIn("기자", script)
        self.assertNotIn("article.summaryLines =", script)


if __name__ == "__main__":
    unittest.main()
