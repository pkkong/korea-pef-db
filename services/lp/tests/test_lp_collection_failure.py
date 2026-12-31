"""Collectors that cannot read their source write a failure report, never '공고 0건'."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))


class CollectorFailureReports(unittest.TestCase):
    """A collector that cannot read its source writes a failure report, never '공고 0건'."""

    def test_ktcu_parse_failure_keeps_the_raw_response_apart(self):
        import tempfile
        import collect_ktcu_program as ktcu
        page = (b'<html><head><title>\xea\xb3\xb5\xec\xa7\x80\xec\x82\xac\xed\x95\xad</title></head><body>'
                b'<div>changed board</div><p>someone@example.org 02-0000-0000 1588-0000 010-0000-0000</p>'
                b'<a href="mailto:someone@example.org">mail</a><span>2026-12-30</span></body></html>')
        with tempfile.TemporaryDirectory() as folder:
            output, raw = Path(folder) / 'ktcu.json', Path(folder) / 'private' / 'ktcu-failed.html'
            with patch.object(ktcu, '_get', return_value=page), \
                 patch.object(sys, 'argv', ['ktcu', '--output', str(output), '--failed-response', str(raw)]):
                with self.assertRaises(ValueError):
                    ktcu.main()
            value = json.loads(output.read_text())
            self.assertEqual(value['notices'], [])
            self.assertIn('Missing or duplicate KTCU board container', value['error'])
            self.assertEqual(value['failed_response']['bytes'], len(page))
            failed = value['failed_response']
            self.assertTrue(failed['kept'])
            self.assertEqual(failed['sha256'], __import__('hashlib').sha256(page).hexdigest())
            self.assertEqual((failed['title'], failed['kept_copy'], failed['masked_contacts']), ('공지사항', 'contacts masked', 5))
            self.assertTrue(failed['received_at'])
            # only a copy with contacts masked is kept; the HTML is otherwise as received.
            kept = raw.read_bytes()
            self.assertTrue(kept.startswith(b'<!-- contacts masked copy of sha256 ' + failed['sha256'].encode()))
            for contact in (b'someone@example.org', b'0000-0000', b'1588-0000'):
                self.assertNotIn(contact, kept)
            self.assertIn(b'<div>changed board</div>', kept)
            self.assertIn(b'<span>2026-12-30</span>', kept)
            # The report itself never carries the raw page.
            self.assertNotIn('changed board', output.read_text())

    def test_ktcu_records_the_status_and_final_address_of_its_last_response(self):
        from lp_collection_failure import LastResponse, report

        def fetch(url):
            fetch.last = {'status': 200, 'final_url': url + '&moved=1'}
            return b'<html><title>x</title></html>'
        last = LastResponse(fetch)
        last('https://www.ktcu.or.kr/PPW-CSB-000101?curPage=1')
        failed = report('2026-12-31T00:00:00+00:00', ValueError('x'), last)['failed_response']
        self.assertEqual((failed['status'], failed['final_url']), (200, 'https://www.ktcu.or.kr/PPW-CSB-000101?curPage=1&moved=1'))
        self.assertFalse(failed['kept'])

    def test_growth_failure_writes_a_report_and_lets_the_run_continue(self):
        import tempfile
        import collect_kgrowth_programs as growth
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'kgrowth.json'
            with patch.object(growth, 'collect', side_effect=TimeoutError('listing timed out')), \
                 patch.object(sys, 'argv', ['kgrowth', '--output', str(output)]):
                growth.main()
            value = json.loads(output.read_text())
        self.assertEqual((value['notices'], value['programs']), ([], []))
        self.assertEqual(value['error'], 'TimeoutError: listing timed out')

    def test_priority_loader_keeps_the_collectors_own_cause(self):
        import tempfile
        from datetime import datetime, timezone
        import collect_priority_lp_programs as priority
        now = datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'ktcu.json'
            path.write_text(json.dumps({'checked_at': now, 'notices': [],
                                        'error': 'ValueError: Missing or duplicate KTCU board container'}))
            result = priority.collect(checked_at=now, collectors={
                'ktcu': lambda: priority.load_ktcu_collection(path, now, {'title': 't'})})
        self.assertIn('Missing or duplicate KTCU board container', result['sources']['ktcu']['error'])
        self.assertEqual(result['sources']['ktcu']['notices'], [])


class PageTitle(unittest.TestCase):
    def test_the_title_is_read_in_the_charset_the_page_declares(self):
        from lp_collection_failure import page_title
        title = '교직원 공제회 공지'
        euc = b'<html><head><meta http-equiv="Content-Type" content="text/html; charset=euc-kr"><title>' + title.encode('cp949') + b'</title>'
        self.assertEqual(page_title(euc), title)
        undeclared = b'<title>' + title.encode('cp949') + b'</title>'
        self.assertEqual(page_title(undeclared), title)
        self.assertEqual(page_title('<meta charset="utf-8"><title> 공지 \n 목록 </title>'.encode()), '공지 목록')
        self.assertEqual(page_title(b'<p>no title</p>'), '')


class GrowthOutage(unittest.TestCase):
    def test_growth_failure_is_listed_as_not_read(self):
        import tempfile
        import report_lp_source_outages as report
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for name in ('priority', 'shared', 'kfinco', 'institution'):
                (folder / name).write_text(json.dumps({'sources': {}, 'notices': [], 'holds': []}))
            (folder / 'growth').write_text(json.dumps({'notices': [], 'error': 'TimeoutError: listing timed out'}))
            rows = report.outages(folder / 'priority', folder / 'shared', folder / 'kfinco', folder / 'institution',
                                  folder / 'growth')
        self.assertEqual(rows, [{'source': 'kgrowth', 'reason': 'TimeoutError: listing timed out'}])


if __name__ == '__main__':
    unittest.main()
