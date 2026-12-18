"""One shared stylesheet: Brief uses it, LP/GP may not re-declare it."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_architecture_contracts as contracts
from scripts import sync_shared_styles
from services.newsletter.web.newsletter_ui import render_app
from services.shared.web import service_assets

ROOT = Path(__file__).resolve().parents[2]
BASE = (ROOT / "services/shared/web/kpef_base.css").read_text(encoding="utf-8")


class SharedStylesheetTests(unittest.TestCase):
    def test_assets_carry_the_stylesheet_byte_for_byte(self):
        self.assertEqual(service_assets.kpef_base_css(), BASE)
        self.assertTrue(service_assets.service_css().startswith('@charset "utf-8";\n' + BASE))
        assets = sync_shared_styles.ASSETS.read_text(encoding="utf-8")
        self.assertEqual(sync_shared_styles.synced_assets(assets, BASE), assets)

    def test_sync_rewrites_only_the_generated_block(self):
        before = f"head\n{sync_shared_styles.embedded_block('.a { color: red; }')}tail\n"
        after = sync_shared_styles.synced_assets(before, ".b { color: blue; }")
        self.assertTrue(after.startswith("head\n") and after.endswith("tail\n"))
        self.assertIn('KPEF_BASE_CSS = """.b { color: blue; }"""', after)
        with self.assertRaises(ValueError):
            sync_shared_styles.embedded_block('.a { content: "\\2022"; }')

    def test_brief_styles_follow_the_design_rules(self):
        css = service_assets.service_css()
        css = re.sub(r"url\([^)]*\)", "", css)
        weights = [int(value) for value in re.findall(r"font-weight:\s*(\d+)", css)]
        self.assertTrue(weights and max(weights) <= 700, weights)
        self.assertNotIn("box-shadow", css)
        action = re.search(r"--action:\s*(#[0-9a-f]{6})", css).group(1)
        for colour in re.findall(r"#[0-9a-fA-F]{6}\b", css):
            channels = [int(colour[index:index + 2], 16) for index in (1, 3, 5)]
            neutral = max(channels) - min(channels) <= 2  # e.g. the documented #f7f7f8
            self.assertTrue(neutral or colour.lower() == action, colour)

    def test_brief_uses_korean_labels_and_shared_parts(self):
        html = render_app("2026-12-17", [], newsletter_only=True)
        self.assertIn('<strong class="service-title">브리프</strong>', html)
        tabs = re.findall(r'class="brief-section-tab(?: [^"]*)?"[^>]*>([^<]+)<', html)
        self.assertEqual(tabs, ["데일리"])  # unopened tabs are hidden (copy rules)
        self.assertIn('<label class="kpef-search">', html)
        script = service_assets.service_js()
        for part in ("kpef-row", "kpef-logo", "kpef-logo-mono", "kpef-row-title", "kpef-row-meta", "kpef-chip small"):
            self.assertIn(part, script)


class SharedStyleContractTests(unittest.TestCase):
    def test_current_tree_passes(self):
        self.assertEqual(contracts.check_shared_style_contract(), [])

    def test_new_redeclaration_in_lp_or_gp_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "lp").mkdir()
            (root / "lp" / "page.py").write_text(
                'CSS = f"""\n.kpef-row {{ padding: 0 }}\n.lp .active {{ color: red }}\n'
                ':root {{ --text: #000; --lp-only: 1px }}\n"""\n',
                encoding="utf-8",
            )
            (root / "lp" / "tests").mkdir()
            (root / "lp" / "tests" / "test_page.py").write_text(".kpef-logo{}", encoding="utf-8")
            baseline = root / "baseline.json"
            baseline.write_text(json.dumps({}), encoding="utf-8")
            with patch.object(contracts, "SHARED_STYLE_CONSUMERS", (root / "lp",)), \
                    patch.object(contracts, "REPO_ROOT", root), \
                    patch.object(contracts, "SHARED_STYLE_BASELINE", baseline):
                found = contracts.shared_style_redeclarations()
                self.assertEqual(found, {"lp/page.py": {"--text": 1, ".kpef-row": 1}})
                violations = contracts.check_shared_style_contract()
                self.assertIn("lp/page.py:redeclares_shared_style:.kpef-row:1>0", violations)
                baseline.write_text(json.dumps(found), encoding="utf-8")
                self.assertEqual(contracts.check_shared_style_contract(), [])


if __name__ == "__main__":
    unittest.main()
