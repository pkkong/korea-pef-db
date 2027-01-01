"""A review that no longer fits holds one program; a newer notice's deadline or amount is not overwritten (2027-01-01)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import lp_credit_programs as credit  # noqa: E402
import lp_program_deadline_reviews as deadlines  # noqa: E402
import lp_program_official_result_reviews as results  # noqa: E402
import lp_program_term_reviews as terms  # noqa: E402
import lp_review_guard as guard  # noqa: E402

IBK = 'ibk-2026-ad0cc4cea10d4090'
SEMA = 'sema-2025-e9b39277c860b2fc'
KDB = 'kdb-2026-a3119e57d7265946'
CORRECTION = 'https://www.ibk.co.kr/cyber/noticeDetailCyber.ibk?pageId=IR03010400&srno=999999'


def ibk(**extra):
    entry = deadlines.load()[IBK]
    value = {'id': IBK, 'institution_id': 'ibk', 'status': '모집 공고',
             'events': [{'type': '모집 공고', 'date': '2026-12-04', 'url': entry['source_url'], 'title': '혁신펀드 모집 공고'}]}
    value.update(extra)
    return value


def correction(date='2026-12-20', title='[정정] 혁신펀드 모집 공고 제출 일정 변경'):
    return {'type': '모집 공고', 'date': date, 'url': CORRECTION, 'title': title}


def from_notice(url, quote='제출 일자 2027.01.08.(금) 15:00까지', key='deadline'):
    return {'extraction_evidence': {key: [{'quote': quote, 'sha256': '0' * 64, 'source_url': url}]}}


class NewerNotices(unittest.TestCase):
    def test_only_a_later_recruitment_or_correction_counts(self):
        url = deadlines.load()[IBK]['source_url']
        program = ibk(events=ibk()['events'] + [
            {'type': '접수 현황', 'date': '2026-12-29', 'url': 'https://x/1', 'title': '접수 현황'},
            {'type': '질의응답', 'date': '2026-12-10', 'url': 'https://x/2', 'title': 'FAQ 추가'},
            correction()])
        self.assertEqual([e['url'] for e in guard.newer_notices(program, url)], [CORRECTION])
        self.assertEqual(guard.newer_notices(ibk(), url), [])

    def test_a_same_day_post_counts_only_with_a_correction_word(self):
        url = deadlines.load()[IBK]['source_url']
        same_day = ibk(events=ibk()['events'] + [
            {'type': '모집 공고', 'date': '2026-12-04', 'url': 'https://x/3', 'title': '혁신펀드 모집 공고(영문)'},
            correction(date='2026-12-04')])
        self.assertEqual([e['url'] for e in guard.newer_notices(same_day, url)], [CORRECTION])


class QAPoints(unittest.TestCase):
    """Cases found in review on 2027-01-01."""
    def test_a_correction_by_type_counts_without_a_correction_word(self):
        url = deadlines.load()[IBK]['source_url']
        for day in ('2026-12-04', '2026-12-20'):
            program = ibk(events=ibk()['events'] + [{'type': '정정 공고', 'date': day, 'url': CORRECTION, 'title': '혁신펀드 공고'}])
            self.assertEqual([e['url'] for e in guard.newer_notices(program, url)], [CORRECTION])

    def test_a_same_day_correction_read_deadline_wins_and_is_written(self):
        program = ibk(deadline='2027-02-15T15:00:00+09:00',
                      events=ibk()['events'] + [{'type': '정정 공고', 'date': '2026-12-04', 'url': CORRECTION, 'title': '혁신펀드 공고'}],
                      **from_notice(CORRECTION))
        holds = []
        self.assertEqual(deadlines.apply([program], deadlines.load(), holds=holds), [])
        self.assertEqual((program['deadline'], len(holds)), ('2027-02-15T15:00:00+09:00', 1))

    def test_a_result_post_with_a_correction_word_is_no_newer_notice(self):
        url = deadlines.load()[IBK]['source_url']
        program = ibk(events=ibk()['events'] + [
            {'type': '접수 현황', 'date': '2026-12-29', 'url': 'https://x/4', 'title': '【접수현황】[재공고] 혁신펀드 접수 현황'}])
        self.assertEqual(guard.newer_notices(program, url), [])


class Deadline(unittest.TestCase):
    def setUp(self):
        self.entries = deadlines.load()
        self.reviewed = self.entries[IBK]['deadline']
        self.original = self.entries[IBK]['source_url']

    def corrected(self, deadline, source=CORRECTION, **extra):
        return ibk(deadline=deadline, events=ibk()['events'] + [correction()], **from_notice(source), **extra)

    def test_without_a_newer_notice_the_review_wins(self):
        program, holds = ibk(deadline='2026-12-28'), []
        self.assertEqual(deadlines.apply([program], self.entries, holds=holds), [IBK])
        self.assertEqual((program['deadline'], holds), (self.reviewed, []))

    def test_a_deadline_read_from_the_correction_is_shown_as_read(self):
        program, holds = self.corrected('2027-01-08T15:00:00+09:00'), []
        self.assertEqual(deadlines.apply([program], self.entries, holds=holds), [])
        self.assertEqual(program['deadline'], '2027-01-08T15:00:00+09:00')
        self.assertEqual([h['program_id'] for h in holds], [IBK])
        self.assertIn('2027-01-08', holds[0]['reason'])

    def test_a_deadline_the_correction_did_not_give_keeps_the_review(self):
        # decided 2027-01-01: a value misread from the old notice must not pass as the correction's value.
        for program in (self.corrected('2027-01-08T15:00:00+09:00', source=self.original),
                        self.corrected('2027-01-08T15:00:00+09:00', source='https://www.ibk.co.kr/common/download.ibk?x=1'),
                        ibk(deadline='2027-01-08T15:00:00+09:00', events=ibk()['events'] + [correction()])):
            holds = []
            self.assertEqual(deadlines.apply([program], self.entries, holds=holds), [IBK])
            self.assertEqual(program['deadline'], self.reviewed)
            self.assertIn('출처가 새 글이 아니어서', holds[0]['reason'])

    def test_a_correction_whose_deadline_was_not_read_keeps_the_review_and_is_listed(self):
        program, holds = ibk(events=ibk()['events'] + [correction()]), []
        self.assertEqual(deadlines.apply([program], self.entries, holds=holds), [IBK])
        self.assertEqual(program['deadline'], self.reviewed)
        self.assertIn('못 읽어', holds[0]['reason'])

    def test_a_same_day_time_change_from_the_correction_wins(self):
        day = self.reviewed[:10]
        for time in ('17:00', '10:00'):
            program, holds = self.corrected(f'{day}T{time}:00+09:00'), []
            self.assertEqual(deadlines.apply([program], self.entries, holds=holds), [])
            self.assertEqual(program['deadline'], f'{day}T{time}:00+09:00')
            self.assertEqual(len(holds), 1)

    def test_a_correction_giving_the_same_day_only_keeps_the_reviewed_time(self):
        program, holds = self.corrected(self.reviewed[:10]), []
        self.assertEqual(deadlines.apply([program], self.entries, holds=holds), [IBK])
        self.assertEqual((program['deadline'], holds), (self.reviewed, []))

    def test_a_same_day_correction_is_judged_like_a_later_one(self):
        program = ibk(deadline='2027-01-08T15:00:00+09:00', events=ibk()['events'] + [correction(date='2026-12-04')],
                      **from_notice(CORRECTION))
        holds = []
        self.assertEqual(deadlines.apply([program], self.entries, holds=holds), [])
        self.assertEqual(program['deadline'], '2027-01-08T15:00:00+09:00')


class Terms(unittest.TestCase):
    NEWER = {'type': '모집 공고', 'date': '2025-05-02', 'url': 'https://www.sema.or.kr/x', 'title': '[변경] 선정계획 공고'}

    def sema(self, **extra):
        entry = terms.load()[SEMA]
        value = {'id': SEMA, 'institution_id': 'sema',
                 'events': [{'type': '모집 공고', 'date': '2025-04-10', 'url': entry['source_url'], 'title': '상반기 선정계획 공고'}],
                 'per_fund_amount_krw': 200_000_000_000}
        value.update(extra)
        return value

    def test_the_misread_figure_is_still_replaced_without_a_newer_notice(self):
        program, holds = self.sema(), []
        self.assertEqual(terms.apply([program], terms.load(), holds=holds), [SEMA])
        self.assertEqual((program['commitment_amount_krw'], 'per_fund_amount_krw' in program, holds), (120_000_000_000, False, []))

    def test_an_amount_read_from_the_correction_is_shown_as_read(self):
        program, holds = self.sema(commitment_amount_krw=150_000_000_000, commitment_label='총 1,500억원',
                                   events=self.sema()['events'] + [self.NEWER],
                                   **from_notice(self.NEWER['url'], '총 1,500억원', 'total')), []
        self.assertEqual(terms.apply([program], terms.load(), holds=holds), [])
        self.assertEqual((program['commitment_amount_krw'], program['commitment_label']), (150_000_000_000, '총 1,500억원'))
        self.assertNotIn('fund_target_label', program)
        self.assertIn('150000000000', holds[0]['reason'])

    def test_a_change_notice_does_not_revive_the_misread_amount(self):
        # 과기공 2025: the old misread 2,400억 stays misread even after a '변경' post is attached.
        entry = terms.load()[SEMA]
        program, holds = self.sema(commitment_amount_krw=240_000_000_000, events=self.sema()['events'] + [self.NEWER],
                                   **from_notice(entry['source_url'], '총 2,400억원', 'total')), []
        self.assertEqual(terms.apply([program], terms.load(), holds=holds), [SEMA])
        self.assertEqual(program['commitment_amount_krw'], 120_000_000_000)
        self.assertIn('출처가 새 글이 아니어서', holds[0]['reason'])


class OneProgramNeverStopsTheRest(unittest.TestCase):
    def test_each_review_that_no_longer_fits_holds_its_program_only(self):
        holds = []
        moved = ibk(events=[{'type': '모집 공고', 'date': '2026-12-04', 'url': 'https://www.ibk.co.kr/other'}])
        self.assertEqual(deadlines.apply([moved], deadlines.load(), holds=holds), [])
        self.assertNotIn('deadline', moved)
        sema = Terms().sema(institution_id='kdb')
        self.assertEqual(terms.apply([sema], terms.load(), holds=holds), [])
        entry = results.load()[KDB]
        early = {'id': KDB, 'institution_id': 'kdb', 'selected_gps': [],
                 'events': [{'type': '모집 공고', 'date': '2026-09-01', 'url': entry['original_url']}]}
        self.assertEqual(results.apply([early], results.load(), holds=holds), [])
        self.assertEqual(early['selected_gps'], [])
        pid, centry = next(iter(credit.load().items()))
        other = {'id': pid, 'institution_id': centry['institution_id'], 'events': [{'url': 'https://x/none'}]}
        self.assertEqual(credit.apply([other], credit.load(), holds=holds), [])
        self.assertEqual([h['program_id'] for h in holds], [IBK, SEMA, KDB, pid])
        self.assertTrue(all(h['reason'].startswith('확인 필요') for h in holds))
        # Without a holds list (older callers) a misfit still raises.
        with self.assertRaises(ValueError):
            deadlines.apply([ibk(events=moved['events'])], deadlines.load())

    def test_publication_lists_every_review_hold(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        for call in ("credit_programs.apply(data['programs'], credit_programs.load(), holds=review_holds)",
                     "term_reviews.apply(data['programs'], reviewed_terms, holds=review_holds)",
                     "deadline_reviews.apply(data['programs'], deadline_reviews.load(), holds=review_holds)",
                     "official_results.apply(data['programs'], official_results.load(), holds=review_holds)"):
            self.assertLess(source.index(call), source.index('label_holds = review_holds + label_holds'))
        self.assertIn("data['program_holds'] = data.get('program_holds', []) + label_holds + [", source)


# 같은 표본(세 도구가 같은 답을 내야 함, decided 2027-01-01): (종류, 제목, 기준 글과 같은 날인지, 새 글인지).
# 기준은 검토한 원문의 날짜(저장 단계·사이트 plan values) 또는 보완을 검토한 날(보완 도구).
NEWER_SAMPLES = [
    ('모집 공고', '모집 공고', False, True),
    ('모집 공고', '모집 공고(영문)', True, False),
    ('모집 공고', '[정정] 모집 공고', True, True),
    ('모집 공고', '추가 모집 공고', True, True),
    ('정정 공고', '모집 공고', True, True),
    ('정정 공고', '모집 공고', False, True),
    ('변경 공고', '공고', False, True),
    ('정정공고', '모집 공고', True, True),
    ('모집  공고', '모집 공고', False, True),
    ('재공고', '재공고', True, True),
    ('최초 모집 공고', '공고', False, True),
    ('공동 모집', '공고', False, True),
    ('접수 현황', '【접수현황】[재공고] 접수 현황', False, False),
    ('접수 현황', '【접수현황】[재공고] 접수 현황', True, False),
    ('선정 결과', '[정정] 선정 결과', False, False),
    ('질의응답', 'FAQ 추가', False, False),
]


class SharedSamples(unittest.TestCase):
    def test_the_shared_samples(self):
        url = deadlines.load()[IBK]['source_url']
        for kind, title, same_day, expected in NEWER_SAMPLES:
            event = {'type': kind, 'date': '2026-12-04' if same_day else '2026-12-20', 'url': CORRECTION, 'title': title}
            with self.subTest(kind=kind, title=title, same_day=same_day):
                self.assertEqual(bool(guard.newer_notices(ibk(events=ibk()['events'] + [event]), url)), expected)


if __name__ == '__main__':
    unittest.main()
