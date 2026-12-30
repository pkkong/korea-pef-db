import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import lp_fact_guard as guard  # noqa: E402

RESULT = {'date': '2026-08-20', 'type': '선정 결과', 'url': 'https://www.kdb.co.kr/r'}
CALL = {'date': '2026-07-10', 'type': '모집 공고', 'url': 'https://www.kdb.co.kr/c'}
STAGES = [{'date': '2026-07-10', 'stage': 'announcement', 'source_url': CALL['url']},
          {'date': '2026-07-27T14:00:00+09:00', 'stage': 'application', 'source_url': CALL['url']},
          {'date': '2026-08-20', 'stage': 'selection', 'source_url': RESULT['url']}]
GPS = [{'name': '컴퍼니케이파트너스', 'source_url': RESULT['url']}, {'name': '스틱인베스트먼트', 'source_url': RESULT['url']},
       {'name': '프리미어파트너스', 'source_url': RESULT['url']}]


def program(pid='kdb-2026-x', **fields):
    value = {'id': pid, 'institution_id': pid.split('-')[0], 'status': '선정 완료', 'status_as_of': '2026-08-20',
             'deadline': '2026-07-27T14:00:00+09:00', 'commitment_amount_krw': 30_000_000_000,
             'commitment_label': '300억원 (PE·VC 합계)', 'events': [CALL, RESULT],
             'selected_gps': [dict(g) for g in GPS], 'schedule_stages': [dict(s) for s in STAGES]}
    value.update(fields)
    return value


def notice(kind, url, title=None, date='2027-01-03'):
    return {'date': date, 'type': kind, 'url': url, 'title': title or kind}


def run(before, after, texts=None, **kwargs):
    lookup = (texts or {}).get
    return guard.keep_previous([before], [after], source_text=lookup, **kwargs)


def without_check(p):
    return {k: v for k, v in p.items() if k != 'fact_check'}


class Losses(unittest.TestCase):
    def test_the_twelve_twenty_eight_losses_keep_only_the_group_that_lost(self):
        cases = {
            'schedule': (program(deadline=None), ['deadline']),                                # IBK 2건
            'outcome': (program(events=[CALL], selected_gps=[], status='접수 마감',
                                schedule_stages=[dict(s) for s in STAGES[:2]]),
                        ['selected_gps', 'result_events']),                                    # 산은 세컨더리
            'amount': (program(commitment_amount_krw=None), ['commitment_amount_krw']),        # 과기공·국민연금
        }
        for group, (new, lost) in cases.items():
            with self.subTest(group=group):
                kept, listed = run(program(), new)
                self.assertEqual(without_check(kept[0]), program())
                self.assertEqual([(k['group'], k['lost'], k['state']) for k in listed], [(group, lost, 'no_source')])
                self.assertTrue(listed[0]['reason'].startswith('확인 필요'))
                self.assertEqual(kept[0]['fact_check'][0]['group'], group)

    def test_only_the_lost_group_is_put_back_other_groups_keep_the_new_run(self):
        new = program(deadline=None, commitment_amount_krw=40_000_000_000, commitment_label='400억원')
        kept, listed = run(program(), new)
        self.assertEqual(kept[0]['deadline'], program()['deadline'])
        self.assertEqual((kept[0]['commitment_amount_krw'], kept[0]['commitment_label']), (40_000_000_000, '400억원'))
        self.assertEqual([k['group'] for k in listed], ['schedule'])

    def test_a_changed_value_is_not_a_loss(self):
        changed = program(deadline='2026-07-28T14:00:00+09:00', commitment_amount_krw=40_000_000_000,
                          events=[CALL, RESULT, notice('선정 결과', 'u2')])
        self.assertEqual(run(program(), changed), ([changed], []))

    def test_new_and_withdrawn_programs_are_not_compared(self):
        new = program('ibk-2026-y', deadline=None)
        self.assertEqual(guard.keep_previous([], [new]), ([new], []))
        empty = program(deadline=None)
        self.assertEqual(guard.keep_previous([program()], [empty], withdrawn={'kdb-2026-x'}), ([empty], []))


class NewOriginals(unittest.TestCase):
    """Each change listed on 12/31, backed by a new original that speaks to it: taken as read."""

    def accepted(self, new, texts=None):
        kept, listed = run(program(), new, texts)
        self.assertEqual(listed, [])
        self.assertEqual(kept, [new])

    def test_recruitment_cancelled(self):
        cancel = notice('기타', 'https://www.kdb.co.kr/cancel', '「KDB 혁신성장」 위탁운용사 모집 취소 공고')
        self.accepted(program(status='모집 취소', deadline=None, selected_gps=[], events=[CALL, cancel]))

    def test_failed_call(self):
        failed = notice('공지', 'https://www.kdb.co.kr/fail', '위탁운용사 선정 유찰 안내')
        self.accepted(program(status='유찰', selected_gps=[], events=[CALL, failed]))

    def test_re_announcement_real_title(self):
        # Real: 12/29 kgrowth collection, 성장사다리펀드2 (3차년도) re-announcement.
        again = notice('모집 공고', 'https://api.pe-vc-lp.com/kgrowth/kgrowth_1134.pdf',
                       '【선정공고】(재공고)「성장사다리펀드2」 2026년(3차년도) 위탁운용사 선정계획 공고')
        self.accepted(program(deadline=None, events=[CALL, RESULT, again]))

    def test_selection_cancelled(self):
        undo = notice('공지', 'https://www.kdb.co.kr/undo', '위탁운용사 선정 취소 안내')
        self.accepted(program(selected_gps=[dict(g) for g in GPS[:2]], events=[CALL, RESULT, undo]))

    def test_manager_replaced_by_a_new_final_selection(self):
        final = notice('최종 선정', 'https://www.kdb.co.kr/final', '위탁운용사 최종 선정 결과')
        gps = [dict(g) for g in GPS[:2]] + [{'name': '새운용', 'source_url': final['url']}]
        self.accepted(program(selected_gps=gps, events=[CALL, RESULT, final]))

    def test_manager_replaced_real_result_title(self):
        # Real: 12/29 kgrowth collection, idx=1145, result of the re-announced call.
        result = notice('선정 결과', 'https://www.kgrowth.or.kr/notice_view.asp?idx=1145&str_type=1&tab=1',
                        '【선정결과】(재공고)「성장사다리펀드2」 2026년(3차년도) 위탁운용사 선정 결과')
        self.accepted(program(selected_gps=[dict(GPS[0])], events=[CALL, RESULT, result]))

    def test_deadline_extension_notice(self):
        ext = notice('공지', 'https://www.kdb.co.kr/ext', '제안서 접수 마감 연장 안내')
        self.accepted(program(deadline=None, events=[CALL, RESULT, ext]))

    def test_amount_corrected_real_change_notice(self):
        # Real: 12/29 kgrowth collection, idx=1082 「지역활성화 투자 펀드」 2024 plan change.
        change = notice('모집 공고', 'https://www.kgrowth.or.kr/notice_view.asp?idx=1082&str_type=1&tab=1',
                        '【선정공고】「지역활성화 투자 펀드」 2024년 위탁운용사 선정계획 변경공고')
        self.accepted(program(commitment_amount_krw=None, commitment_label='', events=[CALL, RESULT, change]))

    def test_amount_correction_named_only_in_the_opening_text(self):
        fix = notice('공지', 'https://www.kdb.co.kr/notice9', '출자사업 안내')
        new = program(commitment_amount_krw=None, events=[CALL, RESULT, fix])
        self.accepted(new, {fix['url']: '출자사업 안내 출자 금액을 아래와 같이 정정합니다.'})

    def test_values_citing_the_new_original_stand_even_with_a_plain_title(self):
        roster = notice('공지', 'https://www.kdb.co.kr/notice10', '공지사항')
        self.accepted(program(selected_gps=[{'name': '새운용', 'source_url': roster['url']}],
                              events=[CALL, RESULT, roster]))


class Unclear(unittest.TestCase):
    def test_disappearance_without_any_new_original_keeps_the_group(self):
        kept, listed = run(program(), program(selected_gps=[dict(GPS[0])]))
        self.assertEqual(kept[0]['selected_gps'], GPS)
        self.assertEqual((listed[0]['group'], listed[0]['state']), ('outcome', 'no_source'))

    def test_a_new_original_that_does_not_speak_to_the_group_is_marked_unclear_not_silent(self):
        qa = notice('질의응답', 'https://www.kdb.co.kr/qa', '질의응답')
        new = program(selected_gps=[dict(GPS[0])], status='접수 마감', events=[CALL, RESULT, qa])
        kept, listed = run(program(), new, today='2027-01-04')
        self.assertEqual((kept[0]['selected_gps'], kept[0]['status']), (GPS, '선정 완료'))
        self.assertEqual(listed[0]['state'], 'unclear')
        self.assertEqual(listed[0]['sources'], [qa['url']])
        self.assertIn('판단하지 못해', listed[0]['reason'])
        self.assertEqual(kept[0]['fact_check'], [{'group': 'outcome', 'lost': ['selected_gps'], 'state': 'unclear',
                                                  'since': '2027-01-04'}])
        self.assertIn('새 원문 판단 필요', guard.kept_lines(listed, '2027-01-04')[0])

    def test_an_applicant_count_does_not_back_a_change_of_managers(self):
        count = notice('접수 결과', 'https://www.kdb.co.kr/count', '위탁운용사 접수 현황')
        kept, listed = run(program(), program(selected_gps=[], events=[CALL, RESULT, count]))
        self.assertEqual(kept[0]['selected_gps'], GPS)
        self.assertEqual(listed[0]['state'], 'unclear')

    def test_boilerplate_in_attachments_is_not_read(self):
        call = notice('모집 공고', 'https://www.kdb.co.kr/next', '2027년 위탁운용사 선정계획 공고')
        texts = guard.notice_text_index([{'url': call['url'], 'title': call['title'], 'body': '공고합니다.',
                                          'attachment_texts': {'a': '선정 취소 기준 … 마감 연장 가능'}}])
        kept, listed = run(program(), program(deadline=None, events=[CALL, RESULT, call]),
                           {call['url']: texts(call['url'])})
        self.assertEqual(listed[0]['state'], 'unclear')
        self.assertEqual(kept[0]['deadline'], program()['deadline'])

    def test_an_old_correction_already_published_does_not_release_a_later_loss(self):
        fix = notice('정정 공고', 'https://www.kdb.co.kr/fix', '정정 공고', '2026-08-25')
        before = program(events=[CALL, RESULT, fix])
        _, listed = run(before, program(events=[CALL, RESULT, fix], deadline=None))
        self.assertEqual((listed[0]['lost'], listed[0]['state']), (['deadline'], 'no_source'))

    def test_putting_back_the_outcome_restores_its_result_notice_and_stage(self):
        new = program(events=[CALL], selected_gps=[], status='접수 마감',
                      schedule_stages=[dict(s) for s in STAGES[:2]])
        kept, _ = run(program(), new)
        self.assertEqual(kept[0]['events'], [CALL, RESULT])
        self.assertEqual([s['stage'] for s in kept[0]['schedule_stages']], ['announcement', 'application', 'selection'])
        self.assertEqual(kept[0]['status'], '선정 완료')

    def test_fact_check_leaves_once_the_facts_are_back(self):
        kept, _ = run(program(), program(deadline=None))
        again, listed = run(kept[0], program())
        self.assertEqual(listed, [])
        self.assertNotIn('fact_check', again[0])


class Days(unittest.TestCase):
    def test_days_kept_carry_over_per_group_and_the_longest_stand_out(self):
        lost = program(deadline=None)
        _, first = run(program(), lost, today='2026-12-31')
        self.assertEqual(first[0]['since'], '2026-12-31')
        _, again = run(program(), lost, previous_kept=first, today='2027-01-02')
        self.assertEqual(again[0]['since'], '2026-12-31')
        # An entry stored before groups existed carries over by program.
        _, legacy = run(program(), lost, previous_kept=[{'program_id': 'kdb-2026-x', 'since': '2026-12-30'}],
                        today='2027-01-02')
        self.assertEqual(legacy[0]['since'], '2026-12-30')
        other = {'program_id': 'ibk-2026-y', 'lost': ['deadline'], 'since': '2027-01-02'}
        lines = guard.kept_lines(again + [other], '2027-01-02T07:00:00+00:00')
        self.assertTrue(lines[0].startswith('::warning title=LP 확인 필요 3일째 (직전 값 유지)::kdb-2026-x'))
        self.assertIn('(2026-12-31부터)', lines[0])
        self.assertEqual(lines[1], '::warning title=LP 확인 필요 (직전 값 유지)::ibk-2026-y: deadline')
        _, fresh = run(program(), lost, previous_kept=[], today='2027-01-05')
        self.assertEqual(fresh[0]['since'], '2027-01-05')

    def test_publication_runs_the_guard_before_storing_with_this_runs_notice_texts(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        guard_at = source.index('fact_guard.keep_previous(')
        self.assertLess(source.index("withdrawals.apply(current, data['programs']"), guard_at)
        self.assertLess(guard_at, source.index("update_aliases(current, data['programs']"))
        self.assertLess(source.index('fact_guard.notice_text_index('), guard_at)
        self.assertIn('source_text=source_text', source[guard_at:guard_at + 400])


if __name__ == '__main__':
    unittest.main()
