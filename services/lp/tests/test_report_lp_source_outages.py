import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src.report_lp_source_outages import outages


class SourceOutages(unittest.TestCase):
    def write(self, folder, name, value):
        path = folder / name
        if value is not None:
            path.write_text(json.dumps(value))
        return path

    def test_each_unread_source_is_listed_once_with_its_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            priority = self.write(folder, 'p.json', {'sources': {
                'ktcu': {'error': 'ValueError: Missing or duplicate KTCU board container'},
                'koreapost': {'notices': []}, 'kexim': {'error': 'TimeoutError: timed out'}}})
            shared = self.write(folder, 's.json', {'holds': [{'stage': 'listing', 'source': 'kvca', 'error': 'HTTP 500'},
                                                             {'stage': 'attachment', 'error': 'skip me'}]})
            kfinco = self.write(folder, 'k.json', None)
            institution = self.write(folder, 'i.json', {'notices': [], 'holds': [
                {'institution_id': 'sema', 'stage': 'institution_listing', 'error': 'HTTP 402'},
                {'institution_id': 'sema', 'stage': 'institution_listing', 'error': 'HTTP 402'},
                {'institution_id': 'kbiz', 'stage': 'institution_attachment', 'error': 'not a listing'}]})
            found = outages(priority, shared, kfinco, institution)
        self.assertEqual([row['source'] for row in found], ['kexim', 'ktcu', 'kfinco', 'sema', 'kvca'])
        self.assertIn('KTCU board container', found[1]['reason'])

    def test_missing_files_are_unread_not_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            found = outages(folder / 'p', folder / 's', folder / 'k', folder / 'i')
        self.assertEqual([row['source'] for row in found], ['priority', 'shared', 'kfinco', 'institution'])

    def test_all_read_reports_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            args = [self.write(folder, 'p', {'sources': {'ktcu': {}}}), self.write(folder, 's', {'holds': []}),
                    self.write(folder, 'k', {}), self.write(folder, 'i', {'notices': [], 'holds': []})]
            self.assertEqual(outages(*args), [])


if __name__ == '__main__':
    unittest.main()
