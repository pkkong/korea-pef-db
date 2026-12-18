"""GP logo slot: one 40px white circle (shared .kpef-logo), monogram when no readable symbol."""
from __future__ import annotations

import unittest

from services.gp.src import gp_service_pages as pages


class GpIdentityTiles(unittest.TestCase):
    def test_wide_wordmark_becomes_a_monogram_in_the_circle(self) -> None:
        # stic_logo.png is registered at 31x16px: a wordmark.
        markup = pages._avatar_markup("https://www.stic.co.kr", pages._avatar_label("스틱인베스트먼트"), "스틱인베스트먼트", "스틱인베스트먼트")
        self.assertNotIn("<img", markup)
        self.assertIn('class="kpef-logo mono"', markup)
        self.assertIn('<span class="kpef-logo-mono">스틱</span>', markup)

    def test_readable_symbol_is_kept_with_monogram_fallback(self) -> None:
        markup = pages._avatar_markup("https://www.kdb.co.kr", "KDB", "한국산업은행", "한국산업은행")
        self.assertIn('class="kpef-logo"', markup)
        self.assertIn("<img", markup)
        # A logo that fails to load leaves the monogram, never an empty circle.
        self.assertIn("classList.add('mono')", markup)
        self.assertIn('<span class="kpef-logo-mono">KDB</span>', markup)

    def test_coloured_discs_and_filled_tiles_become_monograms(self) -> None:
        for homepage, name in [("https://www.mbkpartners.com", "엠비케이파트너스"),
                               ("https://www.imminvestment.com", "아이엠엠인베스트먼트"),
                               ("https://www.hcompany.com", "한앤컴퍼니")]:
            markup = pages._avatar_markup(homepage, pages._avatar_label(name), name, name)
            self.assertIn('class="kpef-logo mono"', markup, name)
            self.assertNotIn("--logo-bg", markup, name)

    def test_labels_are_acronyms_where_the_name_spells_one(self) -> None:
        self.assertEqual(pages._avatar_label("엠비케이파트너스"), "MBK")
        self.assertEqual(pages._avatar_label(""), "GP")

    def test_page_styles_start_with_the_shared_sheet_and_drop_tiles(self) -> None:
        styles = pages._base_styles()
        self.assertIn(".kpef-logo.mono .kpef-logo-mono", styles)
        self.assertNotIn(".gp-avatar", styles)
        self.assertNotIn("gp-profile-preview-logo", styles)


if __name__ == "__main__":
    unittest.main()
