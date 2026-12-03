import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'services/lp/src'))

import probe_shared_lp_history as probe  # noqa: E402

ALIASES = {'kbiz': ['중소기업중앙회'], 'kfcc': ['새마을금고중앙회']}


def row(date, title, issuer=None, url='u'):
    return dict(date=date, title=title, issuer_name=issuer, url=url, channel='kofia_212', listing_url='l')


def test_detail_rows_keep_requested_issuer_pe_titles_inside_window():
    rows = [row('2024-08-14', '[중소기업중앙회] 2024년도 중소기업중앙회 국내 블라인드 PE펀드 선정 공고', url='pe'),
            row('2024-10-21', '[중소기업중앙회] 2024년도 해외채권 절대수익형 위탁운용사 선정 공고', url='bond'),
            row('2026-07-10', '[중소기업중앙회] 2026년도 중소기업중앙회 국내 블라인드 펀드 선정 공고', url='late'),
            row('2025-01-05', '[새마을금고중앙회] 블라인드 PE 위탁운용사 선정', url='other')]
    picked = probe.detail_rows(rows, {'kbiz'}, '2024-01-01', '2025-12-31', ALIASES)
    assert [r['url'] for _, r in picked] == ['pe']


def test_read_details_records_failures_as_holds_without_raising():
    def fetch(url, referer=None, html_kind=None):
        raise OSError('blocked')
    notices, holds = probe.read_details([('kbiz', row('2024-08-14', 't', url='https://www.kofia.or.kr/brd/m_212/view.do?seq=27'))],
                                        fetch, ALIASES, '2026-12-03T00:00:00+00:00')
    assert notices == [] and holds[0]['stage'] == 'detail' and 'blocked' in holds[0]['error']
