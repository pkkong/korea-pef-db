import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

import summarize_lp_board_channel as s  # noqa: E402


def test_markdown_lists_read_listing_pages_even_without_candidate_notices():
    url = 'https://securities.miraeasset.com/bbs/board/message/list.do?searchStartYear=2024'
    summary = s.summarize([{'notices': [], 'holds': [],
                            'coverage': {'moel_eif_ocio': {'listing_pages': [{'url': url, 'count': 3}]}}}])
    text = s.markdown(summary)
    assert 'notices 0' in text
    assert f'| moel_eif_ocio | {url} | 3 |' in text


def test_markdown_without_listing_pages_has_no_page_table():
    assert '## listing pages' not in s.markdown(s.summarize([{'notices': [], 'holds': [], 'coverage': {}}]))
