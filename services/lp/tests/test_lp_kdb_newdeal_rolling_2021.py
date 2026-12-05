import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from services.lp.src import lp_kdb_newdeal_rolling_2021 as rolling
from services.lp.src.lp_notice_triage import compact

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'kdb_newdeal_rolling_2021_texts.json').read_text())
URL = 'https://www.kdb.co.kr/BOUBUF02N00.act?id={}'
DATES = {'recruitment': '2021-04-23', 'applications': '2021-05-20', 'screening': '2021-06-11', 'selection': '2021-06-29'}
STAMP = '2026-12-05T06:50:00+00:00'
KGROWTH = {'url': rolling.KGROWTH_NOTICE_URL, 'sha256': 'a' * 64, 'attachment_hashes': {'x': 'b' * 64}}
SOURCE = {'kind': rolling.BUNDLE_KIND, 'institution_id': 'kdb', 'collection_runs': [47486420643, 47486806083],
          'histories': [{}, {}], 'kgrowth_collection_run': rolling.KGROWTH_RUN, 'kgrowth_bundle': ''}


def _patches(press=None, kgrowth=None):
    notices = {role: {'date': DATES[role], 'event_type': rolling._STAGES[role][0], 'title': role,
                      'url': URL.format(role), 'checked_at': STAMP} for role in rolling._STAGES}
    texts = press or FIXTURE['press']
    attachments = [compact(t) for t in (kgrowth or FIXTURE['kgrowth_texts'])]
    return (mock.patch.object(rolling, '_read', lambda source, checked_at: (notices, texts)),
            mock.patch.object(rolling, '_kgrowth', lambda source: (KGROWTH, None, attachments)))


def _project(press=None, kgrowth=None, current=()):
    first, second = _patches(press, kgrowth)
    with first, second:
        return rolling.project(SOURCE, list(current), STAMP)


class NewDealRolling2021Tests(unittest.TestCase):
    def test_kdb_led_leagues_and_official_roster(self):
        program, _ = _project()
        self.assertEqual(program['asset_scope'], 'PE·VC 공동 모집')
        self.assertEqual(program['commitment_label'], '공동출자 예정 2,010억원')
        self.assertEqual(program['fund_target_label'], '4,600억원')
        self.assertIsNone(program['funding_plan']['lead_institution_own_planned_krw'])
        self.assertEqual([s['name'] for s in program['segments']], ['정시보완 1,200억원', '지역뉴딜', '뉴딜루키'])
        self.assertEqual(program['deadline'], '2021-05-18T16:00:00+09:00')
        self.assertEqual([g['name'] for g in program['selected_gps']],
                         ['이음프라이빗에쿼티', '티에스인베스트먼트', '하나벤처스', '더블유더블유지자산운용',
                          '이노폴리스파트너스', '노틱인베스트먼트', '타임웍스인베스트먼트'])
        # K-Growth's 정시보완 500억원 league and the infrastructure fund stay out.
        names = {g['name'] for g in program['selected_gps']}
        self.assertFalse(names & {'삼천리자산운용', '케이비인베스트먼트', '우리글로벌자산운용'})
        self.assertEqual(program['events'][1]['detail'], '산업은행 주관 리그 19개사 접수(기업투자 전체 27개사)')
        self.assertEqual(program['events'][2]['detail'], '산업은행 주관 리그 11개사 통과(기업투자 전체 19개사)')

    def test_selected_name_outside_the_league_shortlist_is_held(self):
        press = dict(FIXTURE['press'], selection=FIXTURE['press']['selection'].replace('타임웍스인베스트먼트', '가상인베스트먼트'))
        with self.assertRaises(ValueError):
            _project(press)

    def test_moving_a_manager_to_another_league_is_held(self):
        text = FIXTURE['press']['selection']
        moved = text.replace('이노폴리스파트너스\nVC\n뉴딜루키', '뉴딜루키').replace('타임웍스인베스트먼트\nVC',
                                                                     '타임웍스인베스트먼트\nVC\n이노폴리스파트너스\nVC')
        self.assertNotEqual(moved, text)
        with self.assertRaises(ValueError):
            _project(dict(FIXTURE['press'], selection=moved))

    def test_lead_split_must_be_stated_by_kgrowth(self):
        changed = [t.replace('산업은행지역뉴딜', '성장금융지역뉴딜').replace('산업은행 지역뉴딜', '성장금융 지역뉴딜')
                   .replace('4,600산은', '4,600성장') for t in FIXTURE['kgrowth_texts']]
        self.assertNotEqual(changed, FIXTURE['kgrowth_texts'])
        with self.assertRaises(ValueError):
            _project(kgrowth=changed)

    def test_kdb_release_numbers_must_match(self):
        press = dict(FIXTURE['press'], recruitment=FIXTURE['press']['recruitment'].replace('2,430', '2,530', 1))
        with self.assertRaises(ValueError):
            _project(press)

    def test_existing_programme_is_not_duplicated(self):
        program, _ = _project()
        other = copy.deepcopy(program)
        other['id'] = 'kdb-2021-other'
        with self.assertRaises(ValueError):
            _project(current=[other])
        _project(current=[program])

    def test_bundle_shape_is_checked_before_reading(self):
        for bad in ({**SOURCE, 'kind': 'other'}, {**SOURCE, 'collection_runs': ['x', 'y']}, {**SOURCE, 'extra': 1},
                    {**SOURCE, 'histories': [{}]}):
            with self.assertRaises(ValueError):
                rolling.project(bad, [], STAMP)

    def test_kgrowth_bundle_is_pinned(self):
        import base64
        with self.assertRaises(ValueError):
            rolling._kgrowth({**SOURCE, 'kgrowth_bundle': base64.b64encode(b'{}').decode()})


if __name__ == '__main__':
    unittest.main()
