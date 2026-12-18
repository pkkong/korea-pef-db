"""GP logo slot: one 40px white circle (shared .kpef-logo); official logo only when
it was judged readable at 40px and the build keeps a local copy, else the monogram."""
from __future__ import annotations

import unittest

from services.gp.src import gp_logo_display as display
from services.gp.src import gp_service_pages as pages
from services.shared.src.brand_assets import BRAND_ASSET_CACHE


def _slot(homepage: str, name: str) -> str:
    return pages._avatar_markup(homepage, pages._avatar_label(name), name, name)


class GpIdentityTiles(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = dict(BRAND_ASSET_CACHE)
        BRAND_ASSET_CACHE.clear()
        for key in ("kdb.co.kr", "hcompany.com", "mbkpartners.com", "pe.koreainvestment.com"):
            BRAND_ASSET_CACHE[key] = f"assets/brand-marks/{key.replace('.', '-')}.png"

    def tearDown(self) -> None:
        BRAND_ASSET_CACHE.clear()
        BRAND_ASSET_CACHE.update(self._saved)

    def test_readable_local_mark_is_shown_with_monogram_fallback(self) -> None:
        markup = _slot("https://www.kdb.co.kr", "한국산업은행")
        self.assertIn('class="kpef-logo"', markup)
        self.assertIn('src="assets/brand-marks/kdb-co-kr.png"', markup)
        # A logo that fails to load leaves the monogram, never an empty circle.
        self.assertIn("classList.add('mono')", markup)

    def test_mark_on_its_own_tile_keeps_a_white_circle(self) -> None:
        markup = _slot("https://www.hcompany.com", "한앤컴퍼니")
        self.assertIn("<img", markup)
        self.assertNotIn("--logo-bg", markup)
        self.assertNotIn("--logo-border", markup)

    def test_unreadable_marks_are_monograms(self) -> None:
        for homepage, name in [("https://www.mbkpartners.com", "엠비케이파트너스"),
                               ("https://pe.koreainvestment.com", "한국투자프라이빗에쿼티")]:
            markup = _slot(homepage, name)
            self.assertIn('class="kpef-logo mono"', markup, name)
            self.assertNotIn("<img", markup, name)

    def test_readable_mark_without_a_local_copy_is_a_monogram(self) -> None:
        BRAND_ASSET_CACHE.pop("kdb.co.kr")
        self.assertIn('class="kpef-logo mono"', _slot("https://www.kdb.co.kr", "한국산업은행"))

    def test_review_lists_do_not_overlap(self) -> None:
        self.assertFalse(display.READABLE_LOGO_KEYS & display.MONOGRAM_LOGO_KEYS)
        self.assertFalse(display.READABLE_LOGO_KEYS & display.REMOTE_ONLY_LOGO_KEYS)
        self.assertIn("kdb.co.kr", display.READABLE_LOGO_KEYS)
        self.assertIn("mbkpartners.com", display.MONOGRAM_LOGO_KEYS)

    def test_no_pixel_check_in_the_page(self) -> None:
        self.assertNotIn("getImageData", pages._render_service_header())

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
