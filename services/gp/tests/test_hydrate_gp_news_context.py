from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.gp.src.hydrate_gp_news_context import hydrate_archive


class GPNewsContextTests(unittest.TestCase):
    def _create_gp_db(self, path: Path) -> None:
        with sqlite3.connect(path) as conn:
            # Match the minimal pre-People restore shape to cover schema expansion.
            conn.execute("CREATE TABLE news_document (news_id INTEGER PRIMARY KEY)")
            conn.execute(
                """
                CREATE TABLE gp_house (
                    gp_id INTEGER PRIMARY KEY,
                    gp_name TEXT NOT NULL,
                    gp_name_norm TEXT NOT NULL
                )
                """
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
            rows = [
                (2, "엠비케이파트너스", "엠비케이파트너스", "MBK", ""),
                (311, "글랜우드프라이빗에쿼티", "글랜우드프라이빗에쿼티", "글랜우드", ""),
                (17467, "글랜우드크레딧", "글랜우드크레딧", "글랜우드크레딧", ""),
            ]
            for gp_id, gp_name, standard_name, aliases, variants in rows:
                conn.execute("INSERT INTO gp_house VALUES (?, ?, ?)", (gp_id, gp_name, gp_name.lower()))
                conn.execute(
                    """
                    INSERT INTO gp_profile (
                        source_gp_id, standard_gp_name, display_name_ko,
                        legal_entity_name_ko, legal_entity_name_en, alias_names, raw_name_variants
                    ) VALUES (?, ?, ?, '', '', ?, ?)
                    """,
                    (gp_id, standard_name, standard_name, aliases, variants),
                )

    def test_hydrates_news_and_prefers_specific_gp_alias(self) -> None:
        archive = [
            {
                "reportDate": "2026-08-29",
                "articles": [
                    {
                        "url": "https://example.test/glenwood-credit",
                        "title": "글랜우드크레딧, 실리콘투 지분 매각",
                        "source": "테스트뉴스",
                        "summaryText": "글랜우드크레딧이 블록딜로 지분을 처분했다.",
                        "section": "Deal",
                        "subCategory": "Exit",
                    },
                    {
                        "url": "https://example.test/mbk",
                        "title": "MBK, 신규 인수 협상 착수",
                        "source": "테스트뉴스",
                        "summaryText": "관련 거래가 진행 중이다.",
                        "section": "Deal",
                    },
                    {
                        "url": "https://example.test/declared",
                        "title": "운용사 시장 동향",
                        "source": "테스트뉴스",
                        "summaryText": "일반 시장 기사다.",
                        "section": "Market",
                        "gpNames": ["엠비케이파트너스"],
                    },
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "gp.db"
            self._create_gp_db(db_path)

            result = hydrate_archive(db_path, archive)
            repeat_result = hydrate_archive(db_path, archive)

            with sqlite3.connect(db_path) as conn:
                document_columns = {row[1] for row in conn.execute("PRAGMA table_info(news_document)")}
                links = conn.execute(
                    "SELECT entity_ref, entity_name FROM news_entity_link ORDER BY entity_ref"
                ).fetchall()
                tags = conn.execute("SELECT COUNT(*) FROM news_tag").fetchone()[0]

        self.assertIn("title", document_columns)
        self.assertIn("source_url", document_columns)
        self.assertEqual(result["articles"], 3)
        self.assertEqual(result["news_entity_links"], 3)
        self.assertEqual(repeat_result, result)
        self.assertEqual(
            links,
            [
                ("gp:17467", "글랜우드크레딧"),
                ("gp:2", "엠비케이파트너스"),
                ("gp:2", "엠비케이파트너스"),
            ],
        )
        self.assertNotIn(("gp:311", "글랜우드프라이빗에쿼티"), links)
        self.assertEqual(tags, 4)

    def test_brief_profile_link_is_used_only_for_a_known_gp_id(self) -> None:
        archive = [
            {
                "reportDate": "2024-06-28",
                "articles": [
                    {
                        "url": "https://example.test/geps",
                        "title": "공무원연금, 국내 PE 위탁운용사 4곳 선정",
                        "source": "테스트뉴스",
                        "gpProfileLinks": [
                            {"id": "2", "name": "엠비케이파트너스", "url": "https://kpef-gp.vercel.app/gp-2.html"},
                            # Unknown here, and an ID that disagrees with its URL: both ignored.
                            {"id": "9", "name": "아이엠엠프라이빗에쿼티", "url": "https://kpef-gp.vercel.app/gp-9.html"},
                            {"id": "311", "name": "글랜우드", "url": "https://kpef-gp.vercel.app/gp-17467.html"},
                        ],
                    }
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "gp.db"
            self._create_gp_db(db_path)
            hydrate_archive(db_path, archive)
            with sqlite3.connect(db_path) as conn:
                links = conn.execute(
                    "SELECT entity_ref, match_field FROM news_entity_link ORDER BY entity_ref"
                ).fetchall()
        self.assertEqual(links, [("gp:2", "brief_profile_link")])


class BriefIssueBacklink(unittest.TestCase):
    def test_archive_news_links_back_to_its_brief_issue(self) -> None:
        from services.gp.src.gp_service_pages import _render_news_timeline

        html = _render_news_timeline(
            [
                {"title": "아카이브 기사", "source_url": "https://example.test/a", "publisher": "더벨",
                 "published_at": "2024-06-28", "link_source": "gp_public_archive"},
                {"title": "다른 출처 기사", "source_url": "https://example.test/b", "publisher": "더벨",
                 "published_at": "2024-06-27", "link_source": "canonical"},
            ]
        )
        self.assertIn('href="https://kpef-newsletter.vercel.app/?date=2024-06-28">브리프 06.28</a>', html)
        self.assertEqual(html.count("?date="), 1)


class ContractReadRetries(unittest.TestCase):
    """A transient network error is retried; the GP deploy step itself is continue-on-error."""

    def test_retries_network_errors_then_succeeds(self) -> None:
        from services.gp.src.hydrate_gp_news_context import with_retries

        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise OSError("reset")
            return "ok"

        self.assertEqual(with_retries(flaky, delays=(0, 0)), "ok")
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_three_and_does_not_retry_bad_payloads(self) -> None:
        from services.gp.src.hydrate_gp_news_context import with_retries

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
