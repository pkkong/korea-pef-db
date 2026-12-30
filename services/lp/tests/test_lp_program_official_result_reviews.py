import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import lp_program_official_result_reviews as results  # noqa: E402

PID = 'kdb-2026-a3119e57d7265946'


class OfficialResultReviewTests(unittest.TestCase):
    def program(self, entry, **extra):
        return {'id': PID, 'institution_id': 'kdb', 'status': '접수 마감', 'asset_scope': 'PE·VC 공동 모집',
                'selected_gps': [], 'events': [{'type': '모집 공고', 'date': '2026-07-08', 'url': entry['original_url']}],
                'schedule_stages': [{'stage': 'stage', 'label': '모집 공고'}], **extra}

    def test_reviewed_official_roster_is_attached_as_a_selection(self):
        entries = results.load()
        entry = entries[PID]
        program = self.program(entry)
        self.assertEqual(results.apply([program], entries), [PID])
        self.assertEqual([g['name'] for g in program['selected_gps']], ['컴퍼니케이파트너스'])
        self.assertEqual(program['selected_gps'][0]['identity_match'], 'reviewed_official_result')
        self.assertEqual(program['status'], '선정 완료')
        self.assertEqual(program['gp_tracks'], {'컴퍼니케이파트너스': '소형'})
        self.assertIn({'type': '선정 결과', 'date': '2026-08-20', 'title': '선정 결과', 'url': entry['result_url']}, program['events'])
        self.assertIn('186923', program['manager_list_sources']['selected_gps'])

    def test_unquoted_name_wrong_number_or_early_date_is_refused(self):
        entry = results.load()[PID]
        self.assertFalse(results._valid(dict(entry, managers=[{'name': '이스트브릿지파트너스', 'league': '소형'}])))
        self.assertFalse(results._valid(dict(entry, notice_number='186854')))
        program = self.program(dict(entry))
        with self.assertRaises(ValueError):
            results.apply([program], {PID: dict(entry, announced_date='2026-07-01')})

    def test_roster_the_reader_attached_wins(self):
        entries = results.load()
        program = self.program(entries[PID], selected_gps=[{'name': '컴퍼니케이파트너스'}])
        self.assertEqual(results.apply([program], entries), [])


if __name__ == '__main__':
    unittest.main()
