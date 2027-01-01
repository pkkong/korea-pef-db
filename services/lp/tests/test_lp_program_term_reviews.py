"""Reviewed offering figures replace a misread notice (과기공 2025 상반기)."""
import unittest

from services.lp.src import lp_program_term_reviews as terms

URL = 'https://www.sema.or.kr/sema/bbs/B0000022/view.do?nttId=126513&menuNo=200017&searchWrd=%ED%8E%80%EB%93%9C&searchCnd=1&optn1=S&pageIndex=1'


class TermReviewTests(unittest.TestCase):
    def test_reviewed_entry_replaces_the_swapped_figures(self):
        entries = terms.load()
        program = {'id': 'sema-2025-e9b39277c860b2fc', 'institution_id': 'sema',
                   'events': [{'type': '모집 공고', 'url': URL}],
                   'per_fund_amount_krw': 200_000_000_000, 'fund_target_label': '최소 500억원'}
        self.assertEqual(terms.apply([program], entries), ['sema-2025-e9b39277c860b2fc'])
        self.assertNotIn('per_fund_amount_krw', program)
        self.assertEqual(program['commitment_label'], '총 1,200억원')
        self.assertEqual([s['amount_krw'] for s in program['segments']], [20_000_000_000, 100_000_000_000])
        self.assertIn('2,000억원', program['fund_target_label'])

    def test_figure_missing_from_evidence_is_rejected(self):
        entry = dict(terms.load()['sema-2025-e9b39277c860b2fc'])
        entry['segments'] = [dict(entry['segments'][0], amount_krw=30_000_000_000), entry['segments'][1]]
        entry['commitment_amount_krw'] = 130_000_000_000
        self.assertFalse(terms._valid(entry))

    def test_fund_size_alone_can_be_corrected(self):
        entries = terms.load()
        program = {'id': 'kdb-2020-3e5529c3639f2cac', 'institution_id': 'kdb',
                   'events': [{'url': entries['kdb-2020-3e5529c3639f2cac']['source_url']}],
                   'fund_target_label': '최소 2,000억원', 'per_fund_amount_krw': 60_000_000_000}
        terms.apply([program], entries)
        self.assertEqual(program['fund_target_label'], '펀드당 최소 1,000억원(2개 합계 2,000억원 이상)')
        self.assertEqual(program['per_fund_amount_krw'], 60_000_000_000)
        bad = dict(entries['kdb-2020-3e5529c3639f2cac'], fund_target_label='펀드당 최소 1,500억원')
        self.assertFalse(terms._valid(bad))

    def test_other_institution_is_refused(self):
        entries = terms.load()
        program = {'id': 'sema-2025-e9b39277c860b2fc', 'institution_id': 'ktcu', 'events': [{'url': URL}]}
        with self.assertRaises(ValueError):
            terms.apply([program], entries)


class LabelReviewTests(unittest.TestCase):
    """The original's 이내 restored on a stored label (12/31); the figure never changes."""
    VALUEUP = 'kgrowth-2026-bank-valueup-3'

    def program(self, pid=VALUEUP, **fields):
        entry = terms.load_labels()[pid]
        value = {'id': pid, 'institution_id': entry['institution_id'], 'events': [{'type': '모집 공고', 'url': entry['source_url']}],
                 'commitment_amount_krw': 150_000_000_000, 'commitment_label': '1,500억원 · 3개사'}
        value.update(fields)
        return value

    def test_the_reviewed_labels_carry_the_originals_word(self):
        entries = terms.load_labels()
        valueup, ktcu = self.program(), self.program('ktcu-2026-blind-pef', commitment_amount_krw=300_000_000_000,
                                                     commitment_label='총 3,000억원')
        self.assertEqual(terms.apply_labels([valueup, ktcu], entries), ([self.VALUEUP, 'ktcu-2026-blind-pef'], []))
        self.assertEqual((valueup['commitment_label'], valueup['manager_count_label']), ('총 1,500억원 이내', '3개'))
        self.assertEqual(ktcu['commitment_label'], '총 3,000억원 이내')
        self.assertEqual((valueup['commitment_amount_krw'], ktcu['commitment_amount_krw']), (150_000_000_000, 300_000_000_000))
        self.assertNotIn('manager_count_label', ktcu)

    def test_a_label_not_quoted_whole_or_of_another_shape_is_refused(self):
        entry = dict(terms.load_labels()[self.VALUEUP])
        self.assertTrue(terms._valid_label(entry))
        bad = {
            'word not quoted': dict(entry, evidence=entry['evidence'].replace('총1,500억원이내', '총1,500억원')),
            'number not quoted': dict(entry, commitment_label='총 1,600억원 이내'),
            'not a limit word': dict(entry, commitment_label='총 1,500억원'),
            'another word': dict(entry, commitment_label='총 1,500억원 내외'),
            'two numbers': dict(entry, manager_count_label='3개 500억원'),
            'unknown field': dict(entry, segments=[]),
            'no label': {k: v for k, v in entry.items() if k not in terms.LABELS},
            'empty source': dict(entry, source_url=''),
        }
        for name, value in bad.items():
            with self.subTest(name):
                self.assertFalse(terms._valid_label(value))

    def test_a_label_that_no_longer_fits_holds_that_program_only(self):
        # 2027-01-01: one program's label used to stop the whole publication.
        entries = terms.load_labels()
        cases = {
            'amount differs': self.program(commitment_amount_krw=100_000_000_000),
            'count differs': self.program(manager_count=4),
            'count label differs': self.program(manager_count_label='4개사'),
            'other institution': self.program(institution_id='kdb'),
            'other original': self.program(events=[{'type': '모집 공고', 'url': 'https://www.kgrowth.or.kr/other'}]),
        }
        for name, program in cases.items():
            with self.subTest(name):
                before = dict(program)
                other = self.program('ktcu-2026-blind-pef', commitment_amount_krw=300_000_000_000, commitment_label='총 3,000억원')
                changed, holds = terms.apply_labels([program, other], entries)
                self.assertEqual(program, before)
                self.assertEqual(changed, ['ktcu-2026-blind-pef'])
                self.assertEqual(other['commitment_label'], '총 3,000억원 이내')
                self.assertEqual([h['program_id'] for h in holds], [self.VALUEUP])
                self.assertIn('확인 필요', holds[0]['reason'])

    def test_a_correction_notice_that_changes_the_amount_keeps_the_new_figure(self):
        # 밸류업 3차 corrected to 1,800억원 by a new notice: the read value and its label stay, listed for review.
        entries = terms.load_labels()
        url = entries[self.VALUEUP]['source_url']
        corrected = self.program(commitment_amount_krw=180_000_000_000, commitment_label='1,800억원 · 3개사',
                                 events=[{'type': '모집 공고', 'url': url},
                                         {'type': '정정 공고', 'url': 'https://www.kgrowth.or.kr/correction'}])
        changed, holds = terms.apply_labels([corrected], entries)
        self.assertEqual(changed, [])
        self.assertEqual((corrected['commitment_amount_krw'], corrected['commitment_label']), (180_000_000_000, '1,800억원 · 3개사'))
        self.assertIn('amount differs', holds[0]['reason'])

    def test_publication_lists_label_holds_with_the_program_holds(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        self.assertIn("_, label_holds = term_reviews.apply_labels(", source)
        self.assertIn("data['program_holds'] = data.get('program_holds', []) + label_holds + [", source)

    def test_publication_restores_labels_before_the_fact_guard(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        at = source.index('term_reviews.apply_labels(data[\'programs\'], term_reviews.load_labels())')
        self.assertLess(source.index('term_reviews.apply(data[\'programs\'], reviewed_terms, holds=review_holds)'), at)
        self.assertLess(at, source.index('fact_guard.keep_previous('))


if __name__ == '__main__':
    unittest.main()
