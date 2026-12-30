import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import lp_fact_guard as guard  # noqa: E402

RESULT = {'date': '2026-08-20', 'type': '선정 결과', 'url': 'https://www.kdb.co.kr/r'}
CALL = {'date': '2026-07-10', 'type': '모집 공고', 'url': 'https://www.kdb.co.kr/c'}


def program(pid='kdb-2026-x', **fields):
    value = {'id': pid, 'institution_id': pid.split('-')[0], 'status': '선정 완료',
             'deadline': '2026-07-27T14:00:00+09:00', 'commitment_amount_krw': 30_000_000_000,
             'commitment_label': '300억원 (PE·VC 합계)', 'events': [CALL, RESULT],
             'selected_gps': [{'name': '컴퍼니케이파트너스'}]}
    value.update(fields)
    return value


class FactGuard(unittest.TestCase):
    def test_the_twelve_twenty_eight_losses_keep_the_previous_version(self):
        cases = {
            'deadline': program(deadline=None, status='모집 공고'),                       # IBK 2건
            'result_events': program(events=[CALL], selected_gps=[], status='접수 마감'),  # 산은 세컨더리
            'commitment_amount_krw': program(commitment_amount_krw=None),                # 과기공·국민연금
            'segments': program(),
        }
        previous = {**program(), 'segments': [{'name': '크레딧', 'amount_krw': 1}]}
        for fact, new in cases.items():
            with self.subTest(fact=fact):
                before = previous if fact == 'segments' else program()
                kept, listed = guard.keep_previous([before], [new])
                self.assertEqual(kept, [before])
                self.assertIn(fact, listed[0]['lost'])
                self.assertTrue(listed[0]['reason'].startswith('확인 필요'))

    def test_a_dropped_manager_counts_and_a_changed_value_does_not(self):
        _, listed = guard.keep_previous([program()], [program(selected_gps=[{'name': '다른 운용사'}])])
        self.assertEqual(listed[0]['lost'], ['selected_gps'])
        changed = program(deadline='2026-07-28T14:00:00+09:00', commitment_amount_krw=40_000_000_000,
                          events=[CALL, RESULT, {'date': '2026-09-01', 'type': '선정 결과', 'url': 'u2'}])
        kept, listed = guard.keep_previous([program()], [changed])
        self.assertEqual((kept, listed), ([changed], []))

    def test_new_and_withdrawn_programs_are_not_compared(self):
        new = program('ibk-2026-y', deadline=None)
        self.assertEqual(guard.keep_previous([], [new]), ([new], []))
        empty = program(deadline=None)
        self.assertEqual(guard.keep_previous([program()], [empty], withdrawn={'kdb-2026-x'}), ([empty], []))

    def test_a_correction_in_the_original_is_accepted_and_only_disappearance_is_held(self):
        # The original moved the deadline and corrected the amount: taken as read.
        extended = program(deadline='2026-08-03T14:00:00+09:00', commitment_amount_krw=25_000_000_000,
                           commitment_label='250억원 (PE·VC 합계)')
        self.assertEqual(guard.keep_previous([program()], [extended]), ([extended], []))
        # The same run without any correction notice, but the deadline gone: held.
        _, listed = guard.keep_previous([program()], [program(deadline=None)])
        self.assertEqual(listed[0]['lost'], ['deadline'])
        # A published 정정 공고 that removes the deadline or replaces a manager is the original changing.
        fix = {'date': '2026-08-25', 'type': '정정 공고', 'url': 'https://www.kdb.co.kr/fix'}
        corrected = program(deadline=None, selected_gps=[{'name': '정정된 운용사'}], events=[CALL, RESULT, fix])
        self.assertEqual(guard.keep_previous([program()], [corrected]), ([corrected], []))
        # An old correction already in the previous copy does not release a later loss.
        before = program(events=[CALL, RESULT, fix])
        _, listed = guard.keep_previous([before], [program(events=[CALL, RESULT, fix], deadline=None)])
        self.assertEqual(listed[0]['lost'], ['deadline'])

    def test_days_kept_carry_over_and_the_longest_stand_out(self):
        lost = program(deadline=None)
        _, first = guard.keep_previous([program()], [lost], today='2026-12-31')
        self.assertEqual(first[0]['since'], '2026-12-31')
        _, again = guard.keep_previous([program()], [lost], previous_kept=first, today='2027-01-02')
        self.assertEqual(again[0]['since'], '2026-12-31')
        other = {'program_id': 'ibk-2026-y', 'lost': ['deadline'], 'since': '2027-01-02'}
        lines = guard.kept_lines(again + [other], '2027-01-02T07:00:00+00:00')
        self.assertTrue(lines[0].startswith('::warning title=LP 확인 필요 3일째 (직전 값 유지)::kdb-2026-x'))
        self.assertIn('(2026-12-31부터)', lines[0])
        self.assertEqual(lines[1], '::warning title=LP 확인 필요 (직전 값 유지)::ibk-2026-y: deadline')
        # A program no longer kept starts over the next time.
        _, fresh = guard.keep_previous([program()], [lost], previous_kept=[], today='2027-01-05')
        self.assertEqual(fresh[0]['since'], '2027-01-05')

    def test_publication_runs_the_guard_before_storing(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        guard_at = source.index('fact_guard.keep_previous(')
        self.assertLess(source.index("withdrawals.apply(current, data['programs']"), guard_at)
        self.assertLess(guard_at, source.index("update_aliases(current, data['programs']"))


if __name__ == '__main__':
    unittest.main()
