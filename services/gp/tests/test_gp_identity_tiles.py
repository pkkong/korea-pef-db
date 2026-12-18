"""GP logo slot: one 40px white circle (shared .kpef-logo), monogram when no readable symbol."""
from __future__ import annotations

import unittest

from services.gp.src import gp_service_pages as pages


class GpIdentityTiles(unittest.TestCase):
    def test_official_wordmark_is_kept_at_its_registered_size(self) -> None:
        # stic_logo.png is registered at 31x16px: a wordmark, still the official mark.
        markup = pages._avatar_markup("https://www.stic.co.kr", pages._avatar_label("스틱인베스트먼트"), "스틱인베스트먼트", "스틱인베스트먼트")
        self.assertIn('class="kpef-logo"', markup)
        self.assertIn("<img", markup)
        self.assertIn("--logo-img-width: 31px", markup)
        self.assertIn('<span class="kpef-logo-mono">스틱</span>', markup)

    def test_readable_symbol_is_kept_with_monogram_fallback(self) -> None:
        markup = pages._avatar_markup("https://www.kdb.co.kr", "KDB", "한국산업은행", "한국산업은행")
        self.assertIn('class="kpef-logo"', markup)
        self.assertIn("<img", markup)
        # A logo that fails to load leaves the monogram, never an empty circle.
        self.assertIn("classList.add('mono')", markup)
        self.assertIn('<span class="kpef-logo-mono">KDB</span>', markup)

    def test_marks_on_their_own_tile_sit_in_a_white_circle(self) -> None:
        for homepage, name in [("https://www.mbkpartners.com", "엠비케이파트너스"),
                               ("https://www.imminvestment.com", "아이엠엠인베스트먼트"),
                               ("https://www.hcompany.com", "한앤컴퍼니")]:
            markup = pages._avatar_markup(homepage, pages._avatar_label(name), name, name)
            self.assertIn('class="kpef-logo"', markup, name)
            self.assertIn("<img", markup, name)
            # The circle stays white: the registry's disc colour and border are dropped.
            self.assertNotIn("--logo-bg", markup, name)
            self.assertNotIn("--logo-border", markup, name)

    def test_no_registered_mark_means_monogram(self) -> None:
        markup = pages._avatar_markup("", pages._avatar_label("케이와이프라이빗에쿼티"), "x", "케이와이프라이빗에쿼티")
        self.assertIn('class="kpef-logo mono"', markup)
        self.assertNotIn("<img", markup)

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
