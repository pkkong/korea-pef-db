import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import lp_program_deadline_reviews as deadlines  # noqa: E402


class DeadlineReviewTests(unittest.TestCase):
    def program(self, entry):
        return {'id': entry['program_id'], 'institution_id': entry['institution_id'], 'status': '모집 공고',
                'deadline': None, 'events': [{'url': entry['source_url']}],
                'schedule_stages': [{'stage': 'stage', 'label': '모집 공고'}]}

    def test_reviewed_deadline_opens_the_notice(self):
        entries = deadlines.load()
        entry = entries['ibk-2026-ad0cc4cea10d4090']
        program = self.program(entry)
        self.assertEqual(deadlines.apply([program], entries), [entry['program_id']])
        self.assertEqual(program['deadline'], '2026-12-28T15:00:00+09:00')
        self.assertEqual(program['status'], '접수 중')
        self.assertEqual([s['stage'] for s in program['schedule_stages']], ['stage', 'deadline'])

    def test_unquoted_date_or_time_is_rejected(self):
        entry = deadlines.load()['ibk-2026-ad0cc4cea10d4090']
        self.assertFalse(deadlines._valid(dict(entry, deadline='2026-12-29T15:00:00+09:00')))
        self.assertFalse(deadlines._valid(dict(entry, deadline='2026-12-28T18:00:00+09:00')))

    def test_original_must_be_one_of_its_notices(self):
        entries = deadlines.load()
        program = self.program(entries['ibk-2026-ad0cc4cea10d4090'])
        program['events'] = [{'url': 'https://example.com/other'}]
        with self.assertRaises(ValueError):
            deadlines.apply([program], entries)


if __name__ == '__main__':
    unittest.main()
