import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import export_static_site as static


class StaticExportTests(unittest.TestCase):
    def test_brief_becomes_files_that_point_to_the_configured_services(self):
        issue = {"reportDate": "2026-12-21", "visibleDate": "2026.12.21", "articleCount": 1, "articles": [{
            "id": "a", "rank": 0, "section": "GP", "title": "기사", "url": "https://news.example/a", "source": "신문",
            "gpNames": ["가나"], "gpProfileLinks": [{"id": "2", "name": "가나", "url": "https://kpef-gp.vercel.app/gp-2.html"}]}]}
        env = {"NEWSLETTER_PUBLIC_URL": "https://brief.example", "LP_PUBLIC_URL": "https://lp.example", "GP_PUBLIC_URL": "https://gp.example"}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, env):
            archive = Path(folder, "archive.json")
            archive.write_text(json.dumps([issue], ensure_ascii=False), encoding="utf-8")
            out = Path(folder, "site")
            result = static.export("newsletter", out, archive)
            page = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("https://gp.example/gp-2.html", page)
            self.assertNotIn("vercel.app", page + (out / "archive.json").read_text(encoding="utf-8"))
            self.assertIn("/gps https://gp.example/gps 302", (out / "_redirects").read_text(encoding="utf-8"))
            self.assertTrue((out / "404.html").is_file())
            self.assertEqual("2026-12-21", result["report_date"])

    def test_a_link_without_a_page_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "index.html").write_text('<a href="gone.html?x=1">a</a><a href="/index.html">b</a><i data-src="2025Q4"></i>', encoding="utf-8")
            self.assertEqual({"gone.html": "index.html"}, static.missing_links(Path(folder)))

    def test_lp_and_gp_stop_without_a_verified_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            absent = str(Path(folder, "none.json.gz"))
            with patch.dict(os.environ, {"LP_LAST_GOOD_PATH": absent, "GP_LAST_GOOD_PATH": absent}):
                for service in ("lp", "gp"):
                    with self.assertRaises(static.ExportError):
                        static.export(service, Path(folder, service))


if __name__ == "__main__":
    unittest.main()
