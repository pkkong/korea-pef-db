import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from services.lp.src import lp_kdb_growth_support_2020 as growth

TEXTS = json.loads((Path(__file__).parent / 'fixtures' / 'kdb_growth_support_2020_press_texts.json').read_text())
URL = 'https://www.kdb.co.kr/BOUBUF02N00.act?id={}'
DATES = {'recruitment': '2020-02-07', 'applications': '2020-03-09', 'screening': '2020-04-08', 'selection': '2020-04-29'}
STAMP = '2026-12-05T05:00:00+00:00'


def _read(texts):
    notices = {role: {'date': DATES[role], 'event_type': growth._STAGES[role][0], 'title': role,
                      'url': URL.format(role), 'checked_at': STAMP}
               for role in growth._STAGES}
    return lambda source, checked_at: (notices, texts)


SOURCE = {'kind': growth.BUNDLE_KIND, 'institution_id': 'kdb', 'collection_run': 47481034660, 'history': {}}


class GrowthSupport2020Tests(unittest.TestCase):
    def test_kdb_led_leagues_and_official_roster_from_the_four_press_releases(self):
        with mock.patch.object(growth, '_read', _read(TEXTS)):
            program, _ = growth.project(SOURCE, [], STAMP)
        self.assertEqual(program['asset_scope'], 'PE·VC 공동 모집')
        self.assertEqual(program['commitment_label'], '공동 정책출자 예정 6,980억원')
        self.assertEqual(program['funding_plan']['planned_joint_commitment_total_krw'], 6980 * 10**8)
        self.assertIsNone(program['funding_plan']['lead_institution_own_planned_krw'])
        self.assertEqual([s['name'] for s in program['segments']], ['중견', '스케일업 성장 대형VC', '스케일업 성장 일반', '루키'])
        self.assertEqual((program['deadline'], program['deadline_precision']), ('2020-03-06', 'date'))
        names = [g['name'] for g in program['selected_gps']]
        self.assertEqual(len(names), 12)
        # K-Growth's scale-up innovation league stays out of the KDB programme.
        self.assertNotIn('카카오벤처스', names)
        self.assertEqual(program['gp_tracks']['에이티넘인베스트먼트'], '스케일업 성장 일반')
        self.assertTrue(all(g['source_url'] == URL.format('selection') for g in program['selected_gps']))
        self.assertIn('스케일업 혁신 1,820억원은 한국성장금융이 주관', program['contribution_note'])

    def test_a_selected_name_that_never_passed_screening_is_held(self):
        texts = dict(TEXTS, selection=TEXTS['selection'].replace('현대투자파트너스', '가상투자파트너스'))
        with mock.patch.object(growth, '_read', _read(texts)), self.assertRaises(ValueError):
            growth.project(SOURCE, [], STAMP)

    def test_league_table_that_does_not_add_up_is_held(self):
        texts = dict(TEXTS, recruitment=TEXTS['recruitment'].replace('\n480\n', '\n490\n', 1))
        with mock.patch.object(growth, '_read', _read(texts)), self.assertRaises(ValueError):
            growth.project(SOURCE, [], STAMP)

    def test_vehicle_scope_and_lead_split_must_be_stated(self):
        for missing in ('리그별 투자기구 선택은 제한 없음', '공동주관 : 산은(중견, 스케일업 성장, 루키 리그)'):
            texts = dict(TEXTS, recruitment=TEXTS['recruitment'].replace(missing, ''))
            with self.subTest(missing=missing), mock.patch.object(growth, '_read', _read(texts)), \
                    self.assertRaises(ValueError):
                growth.project(SOURCE, [], STAMP)

    def test_existing_programme_with_the_same_release_is_not_duplicated(self):
        with mock.patch.object(growth, '_read', _read(TEXTS)):
            program, _ = growth.project(SOURCE, [], STAMP)
            same = copy.deepcopy(program)
            same['id'] = 'kdb-2020-other'
            with self.assertRaises(ValueError):
                growth.project(SOURCE, [same], STAMP)
            growth.project(SOURCE, [program], STAMP)  # its own identity is accepted

    def test_bundle_shape_is_checked_before_reading(self):
        for bad in ({**SOURCE, 'kind': 'other'}, {**SOURCE, 'collection_run': 'x'}, {**SOURCE, 'extra': 1}):
            with self.assertRaises(ValueError):
                growth.project(bad, [], STAMP)


if __name__ == '__main__':
    unittest.main()
