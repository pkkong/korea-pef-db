"""E-3 step 3: formed funds and actual LP commitments, official sources only.

Reference case: 공무원연금공단 2024 국내 PEF (geps notice 34573, four managers).
No official public record links that selection to a formed fund or an actual
commitment, so the repository file holds no record for it and the page shows
no 결성·약정 section; the records below are test fixtures only.

First real record: 산업은행 국민성장펀드 2026년 2차 스케일업 리그, 스틱인베스트먼트.
The 금융위원회 release of 2026-12-02 lists that league's fund (운용사 스틱인베) as
formed on 11.30 at 10,000억원. The release gives no legal fund name or LP amount.
"""
import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src import lp_fund_commitments as fc
from services.lp.src.lp_program_service import build
from services.lp.tests.test_lp_brief_links import GEPS_ID, geps_program

KDB_2026_ID = 'kdb-2026-037f43770242d210'
KDB_2026_R1_ID = 'kdb-2026-0a1fa5f5993d8c41'
KDB_RESULT = 'https://www.kdb.co.kr/BOUBUF02N00.act?_mnuId=IHIHIR0087'
FSC_RELEASE = 'https://www.fsc.go.kr/po010101/88289'


def _kdb_program(program_id, title, date, roster):
    return {
        'id': program_id, 'institution_id': 'kdb', 'institution_name': '한국산업은행',
        'title': title, 'asset_scope': 'PE·VC', 'status': '선정 완료',
        'events': [{'date': date, 'type': '선정 결과', 'title': '선정 결과', 'url': KDB_RESULT}],
        'selected_gps': [{'name': n, 'id': f'{program_id}-gp-{i}', 'league': league, 'asset_scope': 'PE·VC',
                          'source_url': KDB_RESULT} for i, (n, league) in enumerate(roster)],
    }


def kdb_2026_program():
    """The published 국민성장펀드 2026년 2차 selection roster, as on the LP page."""
    return _kdb_program(KDB_2026_ID, '국민성장펀드(간접투자분야) 정책성펀드 2026년 2차', '2026-07-13', [
        ('도미누스에쿼티파트너스', '중형'), ('우리벤처파트너스', '중형'), ('한국투자파트너스', '중형'),
        ('스틱인베스트먼트', '스케일업'), ('에스엘인베스트먼트', 'AI·반도체-소형'),
        ('에스비아이인베스트먼트', '지역전용'), ('케이비증권/에코프로파트너스', '지역전용')])


def kdb_2026_round1_program():
    """The published 국민성장펀드 2026년 1차 selection roster, as on the LP page."""
    return _kdb_program(KDB_2026_R1_ID, '국민성장펀드(간접투자분야) 정책성펀드 2026년 1차', '2026-05-29', [
        ('삼호그린인베스트먼트', '도전'), ('에이스톤벤처스', '도전'), ('아주아이비투자', '소형'),
        ('파라투스인베스트먼트', '소형'), ('스카이레이크에쿼티파트너스', '대형'), ('에이티넘인베스트먼트', '대형'),
        ('미래에셋벤처투자/브레인자산운용', '코스닥'), ('웰투시인베스트먼트', 'M&A'),
        ('대신프라이빗에쿼티', 'AI·반도체중형'), ('인터베스트', 'AI·반도체중형'), ('키움프라이빗에쿼티', '프로젝트(위탁)')])


SOURCE = {'kind': 'gp_official', 'publisher': '운용사', 'title': '결성 안내', 'url': 'https://gp.example/news/1',
          'date': '2025-01-10'}


def record(**changes):
    base = {'program_id': GEPS_ID, 'gp_name': '프리미어파트너스', 'stage': 'committed',
            'fund_name': '프리미어성장전략엠앤에이4의1호사모투자합자회사', 'fss_fund_id': '23474',
            'amount_krw': None, 'as_of': '2025-01-02', 'source': dict(SOURCE)}
    base.update(changes)
    return base


def load(records, programs=None, schema=fc.SCHEMA):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'c.json'
        path.write_text(json.dumps({'schema': schema, 'records': records}, ensure_ascii=False))
        return fc.load_fund_commitments(programs if programs is not None else [geps_program()], path)


class Validation(unittest.TestCase):
    def assertRejected(self, **changes):
        with self.assertRaises(ValueError):
            fc.validate_record(record(**changes))

    def test_press_reports_are_not_sources(self):
        self.assertRejected(source={**SOURCE, 'kind': 'press'})

    def test_fss_disclosure_proves_formation_only(self):
        self.assertRejected(source={**SOURCE, 'kind': 'fss_disclosure'})
        self.assertEqual(fc.validate_record(record(stage='formed', source={**SOURCE, 'kind': 'fss_disclosure'}))['stage'],
                         'formed')

    def test_amounts_are_stated_or_empty(self):
        self.assertRejected(amount_krw=0)
        self.assertRejected(amount_krw=True)
        self.assertRejected(amount_krw='100억')
        self.assertRejected(stage='withdrawn', amount_krw=10_000_000_000)
        self.assertIsNone(fc.validate_record(record())['amount_krw'])

    def test_sources_dates_and_ids(self):
        self.assertRejected(source={**SOURCE, 'url': 'http://gp.example/news/1'})
        self.assertRejected(source={**SOURCE, 'date': '2025-13-01'})
        self.assertRejected(as_of='')
        self.assertRejected(fss_fund_id='F-1')
        self.assertRejected(stage='selected')
        self.assertRejected(fund_name='')
        self.assertEqual(fc.validate_record(record(stage='withdrawn', fund_name='', fss_fund_id=''))['stage'], 'withdrawn')


class Loading(unittest.TestCase):
    def test_repository_file_is_valid_and_holds_no_unverified_record(self):
        raw = json.loads(fc.DEFAULT_PATH.read_text())
        self.assertEqual(raw['schema'], fc.SCHEMA)
        for entry in raw['records']:
            fc.validate_record(entry)
        records, holds = fc.load_fund_commitments([geps_program(), kdb_2026_program(), kdb_2026_round1_program()])
        self.assertEqual(holds, [])
        self.assertNotIn(GEPS_ID, records)

    def test_repository_stic_scaleup_formation_is_government_sourced(self):
        records, holds = fc.load_fund_commitments([kdb_2026_program(), kdb_2026_round1_program()])
        self.assertEqual(holds, [])
        [formed] = [r for r in records[KDB_2026_ID] if r['gp_name'] == '스틱인베스트먼트']
        self.assertEqual((formed['stage'], formed['amount_krw']), ('formed', 1_000_000_000_000))
        self.assertEqual((formed['source']['kind'], formed['source']['url']),
                         ('government', 'https://www.fsc.go.kr/po010101/88289'))
        # The release does not name the legal fund, the FSS fund or the LP amount.
        self.assertEqual(formed['fss_fund_id'], '')
        self.assertFalse(any(r['stage'] in ('committed', 'paid_in') for r in records[KDB_2026_ID]))

    def test_repository_national_growth_formations_match_the_completed_rows_only(self):
        records, holds = fc.load_fund_commitments([kdb_2026_program(), kdb_2026_round1_program()])
        self.assertEqual(holds, [])
        formed = {(r['program_id'], r['gp_name']): r['amount_krw'] // 100_000_000
                  for rows in records.values() for r in rows}
        # 금융위원회 2026-12-02 결성실적 표 rows marked 완료 (결성금액, 억원).
        self.assertEqual(formed, {
            (KDB_2026_ID, '스틱인베스트먼트'): 10_000, (KDB_2026_ID, '도미누스에쿼티파트너스'): 5_800,
            (KDB_2026_ID, '한국투자파트너스'): 5_800, (KDB_2026_ID, '에스비아이인베스트먼트'): 2_000,
            (KDB_2026_R1_ID, '삼호그린인베스트먼트'): 1_500, (KDB_2026_R1_ID, '에이스톤벤처스'): 1_022,
            (KDB_2026_R1_ID, '아주아이비투자'): 2_000, (KDB_2026_R1_ID, '파라투스인베스트먼트'): 2_000,
            (KDB_2026_R1_ID, '스카이레이크에쿼티파트너스'): 9_875, (KDB_2026_R1_ID, '대신프라이빗에쿼티'): 4_000,
            (KDB_2026_R1_ID, '웰투시인베스트먼트'): 6_000,
        })
        for rows in records.values():
            for r in rows:
                self.assertEqual((r['stage'], r['source']['kind'], r['source']['url'], r['fss_fund_id']),
                                 ('formed', 'government', FSC_RELEASE, ''))
        # First closes only (1차결성), joint managers written differently, and project funds stay out.
        for name in ('우리벤처파트너스', '에이티넘인베스트먼트', '인터베스트', '에스엘인베스트먼트',
                     '미래에셋벤처투자/브레인자산운용', '케이비증권/에코프로파트너스', '키움프라이빗에쿼티'):
            self.assertFalse(any(gp == name for _, gp in formed), name)

    def test_manager_must_be_on_official_roster(self):
        records, holds = load([record(gp_name='한앤컴퍼니')])
        self.assertEqual(records, {})
        self.assertEqual(holds[0]['reason'], 'manager not on the official selected roster')

    def test_spacing_variant_uses_roster_name(self):
        records, holds = load([record(gp_name='프리미어 파트너스')])
        self.assertEqual(holds, [])
        self.assertEqual(records[GEPS_ID][0]['gp_name'], '프리미어파트너스')

    def test_unpublished_program_duplicate_and_bad_entries_are_held(self):
        records, holds = load([record(program_id='other-1'), record(), record(), record(source={})])
        self.assertEqual(len(records[GEPS_ID]), 1)
        self.assertEqual(sorted(h['reason'] for h in holds)[:2], ['duplicate entry', 'program not published'])
        self.assertEqual(len(holds), 3)

    def test_program_without_selected_roster_holds_everything(self):
        program = geps_program()
        program['selected_gps'] = []
        records, holds = load([record()], [program])
        self.assertEqual(records, {})
        self.assertEqual(len(holds), 1)

    def test_missing_or_unknown_file_never_blocks(self):
        self.assertEqual(fc.load_fund_commitments([geps_program()], Path('/nonexistent/x.json')), ({}, []))
        records, holds = load([record()], schema='v0')
        self.assertEqual(records, {})
        self.assertEqual(holds[0]['reason'], 'unknown schema')


class Pages(unittest.TestCase):
    def build(self, records):
        program = geps_program()
        commitments, _ = load(records, [program])
        with tempfile.TemporaryDirectory() as folder:
            built = build({'as_of': '2026-12-11', 'programs': [program], 'fund_commitments': commitments}, Path(folder))
            page = (Path(folder) / f'program-{GEPS_ID}.html').read_text()
        return page, built['public_notice_context']

    def test_no_record_no_section(self):
        page, context = self.build([])
        self.assertNotIn('id="formation"', page)
        self.assertEqual(context['fundCommitments'], [])
        self.assertIn('id="selection"', page)

    def test_stages_are_separate_and_unknowns_are_empty(self):
        formed = record(stage='formed', amount_krw=648_980_000_000,
                        source={**SOURCE, 'kind': 'fss_disclosure', 'url': 'https://www.fss.or.kr/x'})
        withdrawn = record(gp_name='엠비케이파트너스', stage='withdrawn', fund_name='', fss_fund_id='',
                           source={**SOURCE, 'kind': 'lp_official', 'url': 'https://www.geps.or.kr/x'})
        page, context = self.build([formed, record(), withdrawn])
        section = page.split('id="formation"', 1)[1].split('</section>', 1)[0]
        self.assertIn('결성 총액 6,490억원', section)
        self.assertIn('금액 미공개', section)
        self.assertIn('출자 철회', section)
        self.assertEqual(section.count('확인 전'), 3 * 2 + 1 + 1 + 1)  # IMM, Praxis rows; MBK formed/paid; Premier paid
        self.assertIn('금감원 공시 원문', section)
        self.assertIn('선정은 약정이 아닙니다', section)
        stages = [(r['gpName'], r['stage'], r['fssFundId'], r['amountKrw']) for r in context['fundCommitments']]
        self.assertEqual(stages, [('엠비케이파트너스', 'withdrawn', '', None),
                                  ('프리미어파트너스', 'formed', '23474', 648_980_000_000),
                                  ('프리미어파트너스', 'committed', '23474', None)])
        self.assertTrue(all(r['programUrl'].endswith(f'program-{GEPS_ID}.html') for r in context['fundCommitments']))

    def test_names_are_escaped(self):
        page, _ = self.build([record(stage='formed', fund_name='<b>펀드</b>')])
        self.assertNotIn('<b>펀드', page)

    def test_context_keeps_existing_shapes(self):
        _, context = self.build([record()])
        self.assertEqual([n['noticeId'] for n in context['notices']], [GEPS_ID])
        self.assertEqual(context['programs'][0]['id'], GEPS_ID)


class RepositoryPages(unittest.TestCase):
    def test_stic_scaleup_program_page_shows_the_formed_fund(self):
        program = kdb_2026_program()
        commitments, holds = fc.load_fund_commitments([program, kdb_2026_round1_program()])
        self.assertEqual(holds, [])
        commitments = {KDB_2026_ID: commitments[KDB_2026_ID]}
        with tempfile.TemporaryDirectory() as folder:
            built = build({'as_of': '2026-12-17', 'programs': [program], 'fund_commitments': commitments}, Path(folder))
            page = (Path(folder) / f'program-{KDB_2026_ID}.html').read_text()
        section = page.split('id="formation"', 1)[1].split('</section>', 1)[0]
        stic = section.split('스틱인베스트먼트', 1)[1].split('</tr>', 1)[0]
        self.assertIn('국민성장펀드 스케일업 리그 정책성(블라인드) 펀드', stic)
        self.assertIn('결성 총액 10,000억원', stic)
        self.assertIn('2026.11.30 기준', stic)
        self.assertIn('https://www.fsc.go.kr/po010101/88289', stic)
        self.assertEqual(stic.count('확인 전'), 2)  # LP 약정, 납입
        # 1차결성 only in the release: no record, all three stages unconfirmed.
        first_close = section.split('우리벤처파트너스', 1)[1].split('</tr>', 1)[0]
        self.assertEqual(first_close.count('확인 전'), 3)
        rows = built['public_notice_context']['fundCommitments']
        self.assertEqual(sorted(r['gpName'] for r in rows),
                         ['도미누스에쿼티파트너스', '스틱인베스트먼트', '에스비아이인베스트먼트', '한국투자파트너스'])
        self.assertTrue(all((r['stage'], r['fssFundId']) == ('formed', '') for r in rows))


class InstitutionRows(unittest.TestCase):
    def test_kdb_institution_rows_link_each_program_to_its_formations(self):
        programs = [kdb_2026_program(), kdb_2026_round1_program(), geps_program()]
        commitments, holds = fc.load_fund_commitments(programs)
        self.assertEqual(holds, [])
        with tempfile.TemporaryDirectory() as folder:
            build({'as_of': '2026-12-17', 'programs': programs, 'fund_commitments': commitments}, Path(folder))
            kdb = (Path(folder) / 'institution-kdb.html').read_text()
            geps = (Path(folder) / 'institution-geps.html').read_text()
            detail = (Path(folder) / f'program-{KDB_2026_ID}.html').read_text()

        def row(program_id):
            return kdb.split(f'<tr data-program-id="{program_id}">', 1)[1].split('</tr>', 1)[0]
        self.assertIn(f'<a class="history-formation" href="program-{KDB_2026_ID}.html#formation">'
                      '결성 확인 4 / 선정 7곳</a>', row(KDB_2026_ID))
        self.assertIn(f'<a class="history-formation" href="program-{KDB_2026_R1_ID}.html#formation">'
                      '결성 확인 7 / 선정 11곳</a>', row(KDB_2026_R1_ID))
        self.assertIn('id="formation"', detail)  # the link lands on the program's 결성·약정 table
        # No record: nothing at all, never 결성 확인 0.
        self.assertNotIn('class="history-formation"', geps)
        self.assertNotIn('결성 확인', geps)

    def test_row_counts_only_formed_managers_on_the_roster(self):
        program = kdb_2026_program()
        withdrawn = record(program_id=KDB_2026_ID, gp_name='우리벤처파트너스', stage='withdrawn',
                           fund_name='', fss_fund_id='')
        committed = record(program_id=KDB_2026_ID, gp_name='도미누스에쿼티파트너스')
        records, _ = load([withdrawn, committed], [program])
        self.assertEqual(fc.institution_row_html(program, records[KDB_2026_ID], 7), '')
        self.assertEqual(fc.institution_row_html(program, None, 7), '')
        formed = record(program_id=KDB_2026_ID, gp_name='도미누스 에쿼티파트너스', stage='formed')
        records, _ = load([formed, committed], [program])
        self.assertIn('결성 확인 1 / 선정 7곳', fc.institution_row_html(program, records[KDB_2026_ID], 7))

class ContractRows(unittest.TestCase):
    V1_KEYS = {'lpCode', 'lpName', 'programId', 'programName', 'programUrl', 'gpName', 'stage', 'fundName',
               'fssFundId', 'amountKrw', 'asOf', 'sourceUrl'}

    def test_legal_name_flag_is_boolean_and_needs_a_name(self):
        self.assertFalse(fc.validate_record(record())['fund_name_is_legal'])
        self.assertTrue(fc.validate_record(record(fund_name_is_legal=True))['fund_name_is_legal'])
        with self.assertRaises(ValueError):
            fc.validate_record(record(fund_name_is_legal='false'))
        with self.assertRaises(ValueError):
            fc.validate_record(record(stage='withdrawn', fund_name='', fss_fund_id='', fund_name_is_legal=True))

    def test_rows_add_source_kind_and_legal_name_flag_without_changing_v1_keys(self):
        programs = [kdb_2026_program(), kdb_2026_round1_program()]
        commitments, holds = fc.load_fund_commitments(programs)
        self.assertEqual(holds, [])
        rows = fc.context_rows(programs, commitments, 'https://kpef-lp.vercel.app')
        self.assertEqual(len(rows), 11)
        for row in rows:
            self.assertEqual(set(row), self.V1_KEYS | {'sourceKind', 'fundNameIsLegal'})
            self.assertIn(row['sourceKind'], fc.SOURCE_KINDS)
        stic = next(r for r in rows if r['gpName'] == '스틱인베스트먼트')
        self.assertEqual((stic['sourceKind'], stic['fundNameIsLegal'], stic['fundName']),
                         ('government', False, '국민성장펀드 스케일업 리그 정책성(블라인드) 펀드'))
        legal = record(stage='formed', fund_name_is_legal=True, source={**SOURCE, 'kind': 'fss_disclosure'})
        program = geps_program()
        loaded, _ = load([legal], [program])
        [row] = fc.context_rows([program], loaded, 'https://kpef-lp.vercel.app')
        self.assertEqual((row['sourceKind'], row['fundNameIsLegal']), ('fss_disclosure', True))

if __name__ == '__main__':
    unittest.main()
