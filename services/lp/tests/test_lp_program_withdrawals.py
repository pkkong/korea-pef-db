import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src import lp_program_withdrawals as w

SHA = '05f0d6353e207085b006c576aa05637056465a4758664a70dcee54ac8b835d9b'


def entry(pid='nps-2025-vc', **change):
    value = {'program_id': pid, 'institution_id': 'nps', 'title': '2025년 국내 사모투자 <b>',
             'reason': '벤처펀드만 모집', 'source_url': 'https://fund.nps.or.kr/a',
             'attachment_url': 'https://fund.nps.or.kr/f', 'attachment_sha256': SHA,
             'evidence': '(1) 벤처펀드 항 목', 'reviewed_at': '2026-12-03', 'reviewed_by': 'Claude'}
    value.update(change)
    return value


def program(pid, institution='nps'):
    return {'id': pid, 'institution_id': institution, 'institution_name': '국민연금'}


class ProgramWithdrawalTests(unittest.TestCase):
    def load(self, *entries):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'w.json'
            path.write_text(json.dumps({'withdrawals': list(entries)}), encoding='utf-8')
            return w.load(path)

    def test_reviewed_file_is_valid_and_names_the_nps_venture_only_call(self):
        entries = w.load()
        self.assertIn('nps-2025-a021493d0d23958b', entries)
        self.assertEqual(entries['nps-2025-a021493d0d23958b']['institution_id'], 'nps')
        self.assertEqual(w.load(Path('/nonexistent/none.json')), {})

    def test_invalid_entries_are_rejected(self):
        for bad in (entry(attachment_sha256='x'), entry(source_url='http://a'), entry(pid='kdb-2025-x'),
                    entry(evidence=' '), {**entry(), 'extra': 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.load(bad)
        with self.assertRaises(ValueError):
            self.load(entry(), entry())

    def test_published_program_leaves_lists_and_keeps_a_notice_page(self):
        entries = self.load(entry())
        current = {'programs': [program('nps-2025-vc'), program('nps-2024-pe')]}
        kept, withdrawn = w.apply(current, [program('nps-2025-vc'), program('nps-2024-pe')], entries)
        self.assertEqual([p['id'] for p in kept], ['nps-2024-pe'])
        self.assertEqual(set(withdrawn), {'nps-2025-vc'})
        page = w.pages(withdrawn, {'nps': '국민연금'})['program-nps-2025-vc.html']
        self.assertIn('data-program-withdrawn="nps-2025-vc"', page)
        self.assertIn('institution-nps.html', page)
        self.assertNotIn('<b>', page)
        # The next run keeps the notice even though the program is no longer in the baseline.
        kept, again = w.apply({'programs': kept, 'program_withdrawals': withdrawn}, kept, entries)
        self.assertEqual(again, withdrawn)

    def test_unpublished_entry_makes_no_page_and_cannot_return(self):
        entries = self.load(entry())
        kept, withdrawn = w.apply({'programs': []}, [program('nps-2025-vc')], entries)
        self.assertEqual((kept, withdrawn), ([], {}))
        with self.assertRaises(ValueError):
            w.apply({'programs': [], 'program_withdrawals': {'nps-2025-vc': {}}}, [program('nps-2025-vc')], {})
        with self.assertRaises(ValueError):
            w.apply({'programs': [program('nps-2025-vc', 'kdb')]}, [program('nps-2025-vc', 'kdb')], entries)


if __name__ == '__main__':
    unittest.main()
