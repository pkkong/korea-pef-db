"""Brief design pass 2: Korean section names, readable publisher marks, quiet rows."""
from __future__ import annotations

import unittest

from services.newsletter.src import brand_assets
from services.newsletter.src.newsletter_renderer import PUBLISHER_BADGES, refresh_archive_article_assets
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

    def test_summary_cleanup_is_display_only(self):
        script = service_js()
        self.assertIn("const displaySummary = (article) =>", script)
        self.assertIn("기자", script)
        self.assertNotIn("article.summaryLines =", script)


if __name__ == "__main__":
    unittest.main()
