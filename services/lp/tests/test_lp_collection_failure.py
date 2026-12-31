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
        page = b'<html><body><div>changed board</div></body></html>'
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
            self.assertTrue(value['failed_response']['kept'])
            self.assertEqual(raw.read_bytes(), page)
            # The report itself never carries the raw page.
            self.assertNotIn('changed board', output.read_text())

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
