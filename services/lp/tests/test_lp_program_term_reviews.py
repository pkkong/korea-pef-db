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


if __name__ == '__main__':
    unittest.main()
