import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('probe_shared_lp_history', ROOT / 'scripts/probe_shared_lp_history.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

ROW = {'channel': 'kofia_212', 'date': '2024-08-14',
       'title': '[중소기업중앙회] 2024년도 중소기업중앙회 국내 블라인드 PE펀드 선정 공고',
       'url': 'https://www.kofia.or.kr/brd/m_212/view.do?seq=27&srchFr=&srchTo=&srchWord=&srchTp=&multi_itm_seq=0&itm_seq_1=0&itm_seq_2=0&company_cd=&company_nm='}


ALIASES = {'kbiz': ['중소기업중앙회'], 'kfcc': ['새마을금고중앙회']}


def row(date, title, issuer=None, url='u'):
    return dict(date=date, title=title, issuer_name=issuer, url=url, channel='kofia_212', listing_url='l')


class WalkDetailTest(unittest.TestCase):
    def test_detail_rows_keep_requested_issuer_pe_titles_inside_window(self):
        rows = [row('2024-08-14', '[중소기업중앙회] 2024년도 중소기업중앙회 국내 블라인드 PE펀드 선정 공고', url='pe'),
                row('2024-10-21', '[중소기업중앙회] 2024년도 해외채권 절대수익형 위탁운용사 선정 공고', url='bond'),
                row('2026-07-10', '[중소기업중앙회] 2026년도 중소기업중앙회 국내 블라인드 펀드 선정 공고', url='late'),
                row('2025-01-05', '[새마을금고중앙회] 블라인드 PE 위탁운용사 선정', url='other')]
        picked = probe.detail_rows(rows, {'kbiz'}, '2024-01-01', '2025-12-31', ALIASES)
        self.assertEqual([r['url'] for _, r in picked], ['pe'])

    def test_read_details_records_failures_as_holds_without_raising(self):
        def fetch(url, referer=None, html_kind=None):
            raise OSError('blocked')
        notices, holds = probe.read_details([('kbiz', row('2024-08-14', 't', url='https://www.kofia.or.kr/brd/m_212/view.do?seq=27'))],
                                            fetch, ALIASES, '2026-12-03T00:00:00+00:00')
        self.assertEqual(notices, [])
        self.assertEqual(holds[0]['stage'], 'detail')
        self.assertIn('blocked', holds[0]['error'])


class DirectDetailRowsTest(unittest.TestCase):
    def test_known_row_keeps_board_identity(self):
        aliases = probe.shared.load_aliases()
        [(institution, row)] = probe.direct_rows([ROW], aliases)
        self.assertEqual(institution, 'kbiz')
        self.assertEqual(row['source_id'], 'kofia_212:27')
        self.assertEqual(row['listing_url'], probe.shared.CHANNELS['kofia_212'])

    def test_foreign_host_or_channel_is_refused(self):
        aliases = probe.shared.load_aliases()
        with self.assertRaises(ValueError):
            probe.direct_rows([{**ROW, 'url': ROW['url'].replace('www.kofia.or.kr', 'example.com')}], aliases)
        with self.assertRaises(ValueError):
            probe.direct_rows([{**ROW, 'channel': 'other'}], aliases)

    def test_direct_details_use_run_budget_and_report_holds(self):
        seen = []

        def fake_read(picked, fetch, aliases, checked_at):
            seen.append(picked)
            return [], [{'stage': 'detail', 'url': ROW['url'], 'error': 'timed out'}]

        budget = probe.shared._FetchRetryBudget(probe.shared.CHANNELS)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(probe, 'read_details', fake_read):
            code = probe.direct_details([ROW], Path(tmp), budget)
            report = json.loads((Path(tmp) / 'details.json').read_text())
        self.assertEqual(code, 1)
        self.assertEqual(len(seen[0]), 1)
        self.assertEqual(report['holds'][0]['error'], 'timed out')


if __name__ == '__main__':
    unittest.main()
