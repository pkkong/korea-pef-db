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
    """A loss stands only when a new original gave the new value, or its title says the value ends."""

    def accepted(self, new, texts=None):
        kept, listed = run(program(), new, texts)
        self.assertEqual(listed, [])
        self.assertEqual(kept, [new])

    def judged(self, new, group, texts=None):
        """Words only: the previous values stay and the group is listed as needing a judgment."""
        kept, listed = run(program(), new, texts)
        self.assertEqual([(k['group'], k['state']) for k in listed], [(group, 'unclear')])
        for field in guard.GROUPS[group]:
            self.assertEqual(kept[0].get(field), program().get(field), field)
        return kept, listed

    # The outcome ends, and the original's title says so.
    def test_recruitment_cancelled_empties_the_outcome_and_keeps_amount_and_schedule(self):
        cancel = notice('기타', 'https://www.kdb.co.kr/cancel', '「KDB 혁신성장」 위탁운용사 모집 취소 공고')
        new = program(status='모집 취소', deadline=None, commitment_amount_krw=None, commitment_label='',
                      selected_gps=[], events=[CALL, cancel])
        kept, listed = run(program(), new)
        self.assertEqual((kept[0]['status'], kept[0]['selected_gps']), ('모집 취소', []))
        self.assertEqual(kept[0]['deadline'], program()['deadline'])
        self.assertEqual((kept[0]['commitment_amount_krw'], kept[0]['commitment_label']),
                         (30_000_000_000, '300억원 (PE·VC 합계)'))
        self.assertEqual([(k['group'], k['state']) for k in listed], [('schedule', 'cancel_kept'), ('amount', 'cancel_kept')])
        self.assertNotIn('판단 필요 1', guard.summary_markdown(listed))
        self.assertIn('취소 원문, 금액·일정은 직전 값 유지: 2건 (kdb-2026-x)', guard.summary_markdown(listed))

    def test_selection_cancelled_empties_only_the_outcome(self):
        undo = notice('공지', 'https://www.kdb.co.kr/undo2', '위탁운용사 선정 취소 안내')
        new = program(selected_gps=[], status='선정 취소', deadline=None, commitment_amount_krw=None,
                      events=[CALL, RESULT, undo])
        kept, listed = run(program(), new)
        self.assertEqual(kept[0]['selected_gps'], [])
        self.assertEqual((kept[0]['deadline'], kept[0]['commitment_amount_krw']),
                         (program()['deadline'], 30_000_000_000))
        self.assertEqual({k['state'] for k in listed}, {'cancel_kept'})

    def test_failed_call(self):
        failed = notice('공지', 'https://www.kdb.co.kr/fail', '위탁운용사 선정 유찰 안내')
        self.accepted(program(status='유찰', selected_gps=[], events=[CALL, failed]))

    def test_selection_cancelled(self):
        undo = notice('공지', 'https://www.kdb.co.kr/undo', '위탁운용사 선정 취소 안내')
        self.accepted(program(selected_gps=[dict(g) for g in GPS[:2]], events=[CALL, RESULT, undo]))

    # A new value was read from the new original.
    def test_manager_replaced_by_a_new_final_selection(self):
        final = notice('최종 선정', 'https://www.kdb.co.kr/final', '위탁운용사 최종 선정 결과')
        gps = [dict(g) for g in GPS[:2]] + [{'name': '새운용', 'source_url': final['url']}]
        self.accepted(program(selected_gps=gps, events=[CALL, RESULT, final]))

    def test_manager_replaced_real_result_title(self):
        # Real: 12/29 kgrowth collection, idx=1145, result of the re-announced call; the roster is read from it.
        result = notice('선정 결과', 'https://www.kgrowth.or.kr/notice_view.asp?idx=1145&str_type=1&tab=1',
                        '【선정결과】(재공고)「성장사다리펀드2」 2026년(3차년도) 위탁운용사 선정 결과')
        self.accepted(program(selected_gps=[{**GPS[0], 'source_url': result['url']}], events=[CALL, RESULT, result]))

    def test_re_announcement_whose_new_deadline_was_read(self):
        # Real: 12/29 kgrowth collection, 성장사다리펀드2 (3차년도) re-announcement.
        again = notice('모집 공고', 'https://api.pe-vc-lp.com/kgrowth/kgrowth_1134.pdf',
                       '【선정공고】(재공고)「성장사다리펀드2」 2026년(3차년도) 위탁운용사 선정계획 공고')
        stages = [{'date': '2027-01-03', 'stage': 'announcement', 'source_url': again['url']},
                  {'date': '2027-01-20', 'stage': 'deadline', 'source_url': again['url']}, STAGES[2]]
        self.accepted(program(deadline=None, events=[CALL, RESULT, again], schedule_stages=stages))

    def test_values_citing_the_new_original_stand_even_with_a_plain_title(self):
        roster = notice('공지', 'https://www.kdb.co.kr/notice10', '공지사항')
        self.accepted(program(selected_gps=[{'name': '새운용', 'source_url': roster['url']}],
                              events=[CALL, RESULT, roster]))


class NewCallWithoutDeadline(unittest.TestCase):
    """A new recruitment notice whose deadline was not read: the old deadline is not shown as the
    new call's deadline. It is emptied and listed for a judgment."""

    def emptied(self, new, texts=None):
        kept, listed = run(program(), new, texts)
        self.assertIsNone(kept[0]['deadline'])
        self.assertEqual([(k['group'], k['state']) for k in listed], [('schedule', 'emptied')])
        self.assertTrue(listed[0]['reason'].startswith('판단 필요'))
        text = guard.summary_markdown(listed)
        self.assertTrue(text.startswith('### LP 판단 필요 1건'))
        self.assertIn('| 옛 마감 비움 |', text)
        self.assertIn('(옛 마감 비움)', guard.kept_lines(listed, '2027-01-04')[0])
        return kept, listed

    def test_re_announcement_cited_as_the_announcement_stage(self):
        # QA 12/31 minor 1: a new call cited as the announcement stage, no deadline read from it.
        again = notice('공지', 'https://www.kdb.co.kr/again', '위탁운용사 선정계획 공고')
        stages = [{'date': '2027-01-03', 'stage': 'announcement', 'source_url': again['url']}, STAGES[2]]
        kept, _ = self.emptied(program(deadline=None, events=[CALL, RESULT, again], schedule_stages=stages))
        self.assertEqual(kept[0]['schedule_stages'], stages)

    def test_re_announcement_named_in_the_title(self):
        again = notice('모집 공고', 'https://api.pe-vc-lp.com/kgrowth/kgrowth_1134.pdf',
                       '【선정공고】(재공고)「성장사다리펀드2」 2026년(3차년도) 위탁운용사 선정계획 공고')
        self.emptied(program(deadline=None, events=[CALL, RESULT, again]))

    def test_withdrawal_and_re_announcement(self):
        again = notice('공지', 'https://www.kdb.co.kr/redo', '공고 철회 및 재공고')
        self.emptied(program(deadline=None, events=[CALL, RESULT, again]))

    def test_added_call(self):
        more = notice('공지', 'https://www.kdb.co.kr/more', '위탁운용사 추가 모집 안내')
        self.emptied(program(deadline=None, events=[CALL, RESULT, more]))

    def test_a_deadline_extension_is_not_a_new_call(self):
        ext = notice('공지', 'https://www.kdb.co.kr/ext2', '제안서 접수 마감 연장 안내')
        kept, listed = run(program(), program(deadline=None, events=[CALL, RESULT, ext]))
        self.assertEqual(kept[0]['deadline'], program()['deadline'])
        self.assertEqual(listed[0]['state'], 'unclear')


class WordsOnly(unittest.TestCase):
    """The title names the subject but no new value was read: never a silent disappearance."""

    judged = NewOriginals.judged

    def test_deadline_extension_without_the_new_deadline(self):
        ext = notice('공지', 'https://www.kdb.co.kr/ext', '제안서 접수 마감 연장 안내')
        self.judged(program(deadline=None, events=[CALL, RESULT, ext]), 'schedule')

    def test_a_result_notice_named_redo_does_not_release_the_managers(self):
        again = notice('공지', 'https://www.kdb.co.kr/r3', '위탁운용사 재공고 결과 안내')
        self.judged(program(selected_gps=[dict(GPS[0])], events=[CALL, RESULT, again]), 'outcome')

    def test_amount_change_notice_without_the_new_amount(self):
        # Real: 12/29 kgrowth collection, idx=1082 「지역활성화 투자 펀드」 2024 plan change.
        change = notice('모집 공고', 'https://www.kgrowth.or.kr/notice_view.asp?idx=1082&str_type=1&tab=1',
                        '【선정공고】「지역활성화 투자 펀드」 2024년 위탁운용사 선정계획 변경공고')
        self.judged(program(commitment_amount_krw=None, commitment_label='', events=[CALL, RESULT, change]), 'amount')

    def test_amount_correction_named_in_the_title_without_the_amount(self):
        fix = notice('정정 공고', 'https://www.kdb.co.kr/notice9', '출자 금액 정정 공고')
        self.judged(program(commitment_amount_krw=None, events=[CALL, RESULT, fix]), 'amount')

    def test_a_result_notice_whose_roster_was_not_read(self):
        result = notice('선정 결과', 'https://www.kdb.co.kr/r2', '위탁운용사 선정 결과')
        self.judged(program(selected_gps=[dict(GPS[0])], events=[CALL, RESULT, result]), 'outcome')

    def test_a_manager_replacement_whose_new_manager_was_not_read(self):
        swap = notice('공지', 'https://www.kdb.co.kr/swap', '위탁운용사 교체 안내')
        self.judged(program(selected_gps=[dict(GPS[0])], events=[CALL, RESULT, swap]), 'outcome')

    def test_a_cancellation_named_only_in_the_body_is_not_enough(self):
        plain = notice('공지', 'https://www.kdb.co.kr/notice11', '출자사업 안내')
        texts = guard.notice_text_index([{'url': plain['url'], 'title': plain['title'],
                                          'body': '위탁운용사 모집을 취소합니다.'}])
        self.judged(program(deadline=None, events=[CALL, RESULT, plain]), 'schedule', {plain['url']: texts(plain['url'])})


class Negations(unittest.TestCase):
    judged = NewOriginals.judged

    def test_not_cancelled_does_not_end_the_value(self):
        same = notice('공지', 'https://www.kdb.co.kr/same', '위탁운용사 모집 취소하지 않음 안내')
        self.judged(program(deadline=None, events=[CALL, RESULT, same]), 'schedule')

    def test_no_deadline_change_does_not_back_a_missing_deadline(self):
        same = notice('공지', 'https://www.kdb.co.kr/nochange', '접수 마감 변경 없음 안내')
        self.judged(program(deadline=None, events=[CALL, RESULT, same]), 'schedule')

    def test_reading_of_negations(self):
        for text, ending in (('모집 취소 공고', True), ('선정 취소 안내', True), ('유찰 안내', True),
                             ('모집 취소하지 않음', False), ('선정 취소 없음', False), ('취소되지 않습니다', False),
                             ('유찰 아님', False), ('마감 변경 없음', False), ('취소 불가', False),
                             ('일정 연기, 모집은 취소하지 않음 / 2차 모집 취소', True),
                             # QA 12/31 minor 2: a negation in front of the word.
                             ('미취소 안내', False), ('위탁운용사 미취소 안내', False), ('비취소 대상', False),
                             ('선정 미철회', False), ('(미취소)', False), ('미 취소', False),
                             # A question or a rule is not an ending.
                             ('선정 취소 여부 검토', False), ('취소 예정', False), ('선정 취소 기준 안내', False),
                             ('취소 요청 접수', False),
                             # A word that only ends in 미/비 is not a negation.
                             ('준비취소', True), ('사업 준비 취소', True), ('모집 무산', True)):
            with self.subTest(text):
                self.assertEqual(guard.ends(text), ending)

    def test_a_negated_or_uncertain_ending_keeps_the_managers_for_a_judgment(self):
        for title in ('위탁운용사 미취소 안내', '선정 취소 여부 검토 중'):
            with self.subTest(title):
                note = notice('공지', 'https://www.kdb.co.kr/maybe', title)
                self.judged(program(selected_gps=[dict(GPS[0])], events=[CALL, RESULT, note]), 'outcome')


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
        self.assertIn('새 값을 읽지 못해', listed[0]['reason'])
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
        # Not read as a cancellation; a new call without a deadline: emptied for a judgment.
        self.assertEqual(listed[0]['state'], 'emptied')
        self.assertIsNone(kept[0]['deadline'])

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


class MorningList(unittest.TestCase):
    def test_the_run_summary_lists_what_needs_judging_first(self):
        kept = [{'program_id': 'kdb-2026-x', 'group': 'schedule', 'lost': ['deadline'], 'state': 'unclear',
                 'since': '2027-01-04', 'sources': ['https://www.kdb.co.kr/ext']},
                {'program_id': 'ibk-2026-y', 'group': 'amount', 'lost': ['commitment_amount_krw'],
                 'state': 'no_source', 'since': '2026-12-31'}]
        text = guard.summary_markdown(kept)
        self.assertTrue(text.startswith('### LP 판단 필요 1건'))
        self.assertIn('| kdb-2026-x | schedule | deadline | 직전 값 유지 | 2027-01-04 | 1건 |', text)
        self.assertIn('원문 없이 직전 값 유지: 1건 (ibk-2026-y)', text)
        self.assertNotIn('https://', text)
        self.assertIn('### LP 판단 필요 0건\n\n없음', guard.summary_markdown([]))

    def test_the_stored_check_writes_the_list_to_the_run_summary(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'verify_lp_publication.py').read_text()
        at = source.index('fact_guard.kept_lines(')
        self.assertIn("fact_guard.summary_markdown(result.get('kept_previous_facts', []))", source[at:at + 600])
        # The result step writes it, after whether this run was stored.
        self.assertIn('kept_markdown=', source[at:at + 600])


class NotPublic(unittest.TestCase):
    """fact_check and the kept list are internal: no public page or public JSON carries them."""

    def test_public_pages_and_json_carry_no_internal_check(self):
        import copy
        import json
        import tempfile
        from lp_program_aliases import alias_pages
        from lp_program_service import build
        from services.lp.tests.test_lp_history_import_preflight import payload_fixture, current_fixture
        data = current_fixture(payload_fixture())
        marker = 'INTERNAL-CHECK-7f3a'
        for item in data['programs']:
            item['fact_check'] = [{'group': 'schedule', 'lost': ['deadline'], 'state': 'unclear', 'since': marker}]
        data['kept_previous_facts'] = [{'program_id': data['programs'][0]['id'], 'group': 'schedule',
                                        'lost': ['deadline'], 'state': 'unclear', 'reason': guard.REASONS['unclear'],
                                        'since': marker, 'sources': ['https://example.org/' + marker]}]
        data['program_holds'] = list(data.get('program_holds') or []) + [
            {'program_id': data['programs'][0]['id'], 'reason': guard.REASONS['unclear'] + marker}]
        with tempfile.TemporaryDirectory() as folder:
            built = build(copy.deepcopy(data), Path(folder))
            public = {f.name: f.read_text() for f in Path(folder).rglob('*') if f.is_file()}
        public.update(alias_pages(data['programs'], data.get('program_aliases') or []))
        public['public_notice_context.json'] = json.dumps(built['public_notice_context'], ensure_ascii=False)
        self.assertGreater(len(public), 3)
        for name, text in public.items():
            for word in (marker, 'fact_check', 'kept_previous_facts', '확인 필요', '판단 필요', '직전 값'):
                self.assertNotIn(word, text, name)


class DeadlineTime(unittest.TestCase):
    """A same-day deadline without its time is a loss, never a new value (중기중앙회 163452, 12/31)."""
    TIMED = {'deadline': '2026-07-31T15:00:00+09:00', 'deadline_precision': 'datetime',
             'schedule_stages': [dict(STAGES[0]), {'date': '2026-07-31T15:00:00+09:00', 'stage': 'application',
                                                   'source_url': CALL['url'], 'precision': 'datetime'}]}
    DAY = {'deadline': '2026-07-31', 'deadline_precision': 'date',
           'schedule_stages': [dict(STAGES[0]), {'date': '2026-07-31', 'stage': 'application',
                                                 'source_url': CALL['url'], 'precision': 'date'}]}

    def test_time_dropped_without_a_new_original_keeps_day_and_time(self):
        kept, listed = run(program(**self.TIMED), program(**self.DAY))
        self.assertEqual(without_check(kept[0]), program(**self.TIMED))
        self.assertEqual([(k['group'], k['lost'], k['state']) for k in listed], [('schedule', ['deadline_time'], 'no_source')])

    def test_a_new_original_read_as_the_day_alone_does_not_take_the_time_away(self):
        new_url = 'https://www.kbiz.or.kr/new-link'
        day = {**self.DAY, 'schedule_stages': [dict(STAGES[0]), {'date': '2026-07-31', 'stage': 'deadline',
                                                                 'source_url': new_url, 'precision': 'date'}]}
        after = program(events=[CALL, RESULT, notice('모집 공고', new_url)], **day)
        kept, listed = run(program(**self.TIMED), after)
        self.assertEqual((kept[0]['deadline'], kept[0]['deadline_precision']), ('2026-07-31T15:00:00+09:00', 'datetime'))
        self.assertIn({'date': '2026-07-31T15:00:00+09:00', 'stage': 'application', 'source_url': CALL['url'],
                       'precision': 'datetime'}, kept[0]['schedule_stages'])
        self.assertNotIn('2026-07-31', [s['date'] for s in kept[0]['schedule_stages']])
        self.assertEqual([(k['lost'], k['state'], k['sources']) for k in listed], [(['deadline_time'], 'unclear', [new_url])])

    def test_another_day_or_a_new_time_is_a_changed_value(self):
        for deadline in ('2026-08-07', '2026-07-31T17:00:00+09:00'):
            with self.subTest(deadline=deadline):
                after = program(**{**self.TIMED, 'deadline': deadline})
                self.assertEqual(run(program(**self.TIMED), after), ([after], []))
        self.assertEqual(run(program(**self.DAY), program(**self.TIMED))[1], [])

    def test_a_lost_deadline_and_its_time_are_one_loss(self):
        kept, listed = run(program(**self.TIMED), program(deadline=None))
        self.assertEqual(listed[0]['lost'], ['deadline'])
        self.assertEqual(kept[0]['deadline'], '2026-07-31T15:00:00+09:00')


class ReviewedOffering(unittest.TestCase):
    """A reviewed offering replaces a misread per-fund figure (과기공 2025 상반기, 12/31)."""
    SEMA = 'sema-2025-e9b39277c860b2fc'

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
        import lp_program_term_reviews as terms
        self.terms = terms
        self.entries = terms.load()
        url = self.entries[self.SEMA]['source_url']
        self.before = {'id': self.SEMA, 'institution_id': 'sema', 'events': [{'type': '모집 공고', 'url': url}],
                       'deadline': '2025-04-30T16:00:00+09:00', 'manager_count_label': '3개사',
                       'per_fund_amount_krw': 200_000_000_000}

    def reviewed(self, program):
        program = {**program, 'events': [dict(e) for e in program['events']]}
        self.terms.apply([program], self.entries)
        return program

    def test_the_reviewed_total_stands_and_the_misread_per_fund_figure_goes(self):
        after = self.reviewed(self.before)
        kept, listed = guard.keep_previous([self.before], [after], reviewed=self.terms.amount_reviews(self.entries))
        self.assertEqual(listed, [])
        self.assertNotIn('per_fund_amount_krw', kept[0])
        self.assertEqual((kept[0]['commitment_label'], kept[0]['commitment_amount_krw']), ('총 1,200억원', 120_000_000_000))
        self.assertEqual([s['name'] for s in kept[0]['segments']], ['바이오·헬스케어', '크레딧'])

    def test_without_the_review_the_old_figure_is_kept_as_before(self):
        after = self.reviewed(self.before)
        kept, listed = guard.keep_previous([self.before], [after])
        self.assertEqual(kept[0]['per_fund_amount_krw'], 200_000_000_000)
        self.assertEqual([(k['lost'], k['state']) for k in listed], [(['per_fund_amount_krw'], 'no_source')])

    def test_the_review_backs_only_what_it_replaced_and_only_while_shown(self):
        reviews = self.terms.amount_reviews(self.entries)
        cases = {
            'label differs': {'commitment_label': '총 1,300억원'},
            'segment changed': {'segments': [{'name': '크레딧', 'amount_krw': 100_000_000_000, 'manager_count': '2개사',
                                              'per_fund_amount_krw': 50_000_000_000}]},
            'total gone too': {'commitment_amount_krw': None},
        }
        for name, change in cases.items():
            with self.subTest(name):
                after = {**self.reviewed(self.before), **change}
                kept, listed = guard.keep_previous([self.before], [after], reviewed=reviews)
                self.assertEqual(kept[0]['per_fund_amount_krw'], 200_000_000_000)
                self.assertEqual(listed[0]['group'], 'amount')
        other = program(commitment_amount_krw=None)
        kept, listed = guard.keep_previous([program()], [other], reviewed=reviews)
        self.assertEqual(kept[0]['commitment_amount_krw'], 30_000_000_000)

    def test_a_review_without_an_offering_takes_nothing_away(self):
        self.assertNotIn('kdb-2020-3e5529c3639f2cac', self.terms.amount_reviews(self.entries))

    def test_publication_gives_the_guard_the_reviews_it_applied(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        guard_at = source.index('fact_guard.keep_previous(')
        self.assertLess(source.index('term_reviews.apply(data[\'programs\'], reviewed_terms, holds=review_holds)'), guard_at)
        self.assertIn('reviewed=term_reviews.amount_reviews(reviewed_terms)', source[guard_at:guard_at + 400])


if __name__ == '__main__':
    unittest.main()
