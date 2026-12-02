import copy
import json
import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
from kgrowth_program_review import attachment_teams, project, recipes, reviewed_programs  # noqa: E402

CHECKED = '2026-12-03T00:00:00+00:00'
NOTICE2 = 'https://www.kgrowth.or.kr/down_file.asp?idx=860&SelType=Notice2'


class JointIbkRecipeTests(unittest.TestCase):
    """2024 IBK 혁신펀드: IBK·성장금융 공동 공고를 성장금융 게시 원문으로 IBK 사업에 붙인다."""

    def setUp(self):
        self.notices = json.loads((Path(__file__).parent / 'fixtures/kgrowth_ibk_2024_innovation.json').read_text())
        self.recipe = next(r for r in recipes() if r['id'] == 'ibk-2024-innovation-fund')

    def by_id(self, notices, source_id):
        return next(n for n in notices if n['source_id'] == source_id)

    def test_joint_program_is_published_under_ibk_with_all_stages(self):
        p = project(self.recipe, self.notices, CHECKED)
        self.assertEqual((p['institution_id'], p['institution_name']), ('ibk', 'IBK기업은행'))
        self.assertEqual(p['status'], '선정 완료')
        self.assertEqual(p['asset_scope'], 'PE·VC 공동 모집')
        self.assertEqual(p['commitment_amount_krw'], 200_000_000_000)
        self.assertEqual(p['deadline'], '2024-11-25T16:00:00+09:00')
        self.assertEqual([e['type'] for e in p['events']], ['모집 공고', '접수 현황', '서류심사 결과', '최종 선정'])
        self.assertEqual([len(p['applicants_gps']), len(p['shortlisted_gps']), len(p['selected_gps'])], [34, 12, 7])
        self.assertTrue(all(g['id'].startswith('ibk-') and g['asset_scope'] == 'PE·VC 공동 모집'
                            for g in p['selected_gps']))
        self.assertEqual(p['gp_tracks']['케이런벤처스'], '전문분야 · 모빌리티')
        self.assertEqual(sum(s['amount_krw'] for s in p['segments']), p['commitment_amount_krw'])

    def test_glued_table_must_be_rebuilt_exactly(self):
        source = next(s for s in self.recipe['sources'] if s['source_id'] == '877')
        layout = copy.deepcopy(source['attachment_table'])
        layout['rows'][0]['names'] = ['아주아이비투자인터베스트']  # one glued name is not two GPs
        with self.assertRaises(ValueError):
            attachment_teams(self.by_id(self.notices, '877'), layout, '최종 선정')
        layout = copy.deepcopy(source['attachment_table'])
        layout['rows'][0]['names'] = ['인터베스트', '아주아이비투자']  # stated 가나다 order
        with self.assertRaisesRegex(ValueError, '가나다'):
            attachment_teams(self.by_id(self.notices, '877'), layout, '최종 선정')
        changed = copy.deepcopy(self.notices)
        n = self.by_id(changed, '877')
        url = source['attachment_table']['attachment_url']
        n['attachment_texts'][url] = n['attachment_texts'][url].replace('인터베스트', '인터베스트파트너스')
        with self.assertRaisesRegex(ValueError, 'differs'):
            project(self.recipe, changed, CHECKED)

    def test_joint_issuer_and_pinned_files_are_required(self):
        changed = copy.deepcopy(self.notices)
        n = self.by_id(changed, '860')
        for url in n['attachment_texts']:
            n['attachment_texts'][url] = n['attachment_texts'][url].replace('IBK기업은행(이하', 'IBK(이하')
        with self.assertRaises(ValueError):
            project(self.recipe, changed, CHECKED)
        changed = copy.deepcopy(self.notices)
        self.by_id(changed, '860')['attachment_hashes'].pop(NOTICE2)
        with self.assertRaisesRegex(ValueError, 'attachment changed'):
            project(self.recipe, changed, CHECKED)
        changed = copy.deepcopy(self.notices)
        self.by_id(changed, '860')['attachment_hashes'][NOTICE2] = '1' * 64  # unpinned form archive
        self.assertEqual(project(self.recipe, changed, CHECKED)['id'], 'ibk-2024-innovation-fund')
        recipe = copy.deepcopy(self.recipe)
        recipe['facts']['deadline']['attachment_url'] = NOTICE2
        with self.assertRaisesRegex(ValueError, 'pinned'):
            project(recipe, self.notices, CHECKED)

    def test_only_listed_joint_institutions(self):
        for change in ({'institution_id': 'nps'}, {'id': 'kgrowth-2024-ibk'}, {'joint_issuer': {}}):
            recipe = {**copy.deepcopy(self.recipe), **change}
            with self.assertRaisesRegex(ValueError, 'joint institution'):
                project(recipe, self.notices, CHECKED)

    def test_reviewed_programs_include_the_joint_program(self):
        programs, _ = reviewed_programs(self.notices, CHECKED)
        self.assertIn('ibk-2024-innovation-fund', [p['id'] for p in programs])


if __name__ == '__main__':
    unittest.main()
