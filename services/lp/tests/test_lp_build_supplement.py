import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src import lp_build_supplement as s


def state(*programs, withdrawn=()):
    return {'data': {'programs': [copy.deepcopy(p) for p in programs], 'program_withdrawals': {w: {} for w in withdrawn}}}


KDB = {'id': 'kdb-1', 'institution_id': 'kdb', 'commitment_amount_krw': None,
       'funding_plan': {'planned_joint_commitment_total_krw': 120}, 'events': [{'url': 'https://x/1'}]}
IBK = {'id': 'ibk-1', 'institution_id': 'ibk', 'asset_scope': 'PE', 'events': [{'url': 'https://x/2'}]}
NEW = {'id': 'koreapost-1', 'institution_id': 'koreapost', 'events': [{'url': 'https://x/3'}]}
AMOUNT = {'program_id': 'kdb-1', 'field': 'commitment_amount_krw', 'kind': 'kdb_joint_total', 'value': 120, 'stored_value': None}
SCOPE = {'program_id': 'ibk-1', 'field': 'asset_scope', 'kind': 'hand_fix', 'value': 'PE·VC 공동 모집', 'stored_value': 'PE'}


def sup(fields=(), programs=(), hides=()):
    return {'base_run': '3aab319fce7853db093a3c9c', 'fields': list(fields), 'programs': [{'program': p} for p in programs],
            'screen_hide': list(hides)}


class Apply(unittest.TestCase):
    def test_fills_an_empty_or_old_value_on_a_copy(self):
        base = state(KDB, IBK)
        out, report = s.apply(base, sup([AMOUNT, SCOPE]))
        p = {x['id']: x for x in out['data']['programs']}
        self.assertEqual(p['kdb-1']['commitment_amount_krw'], 120)
        self.assertEqual(p['ibk-1']['asset_scope'], 'PE·VC 공동 모집')
        self.assertEqual(len(report['applied']), 2)
        self.assertIsNone(base['data']['programs'][0]['commitment_amount_krw'])

    def test_a_value_the_store_already_has_is_reported_as_stored(self):
        _, report = s.apply(state(KDB, dict(IBK, asset_scope='PE·VC 공동 모집')), sup([SCOPE]))
        self.assertEqual(report['stored'], [['ibk-1', 'asset_scope']])

    def test_a_newer_collected_value_stops_and_names_both(self):
        with self.assertRaisesRegex(s.Stop, r"store says otherwise: ibk-1 asset_scope = \"VC\".*PE·VC"):
            s.apply(state(dict(IBK, asset_scope='VC')), sup([SCOPE]))

    def test_a_missing_program_stops(self):
        with self.assertRaisesRegex(s.Stop, 'no program'):
            s.apply(state(KDB), sup([SCOPE]))

    def test_a_joint_amount_must_be_the_stored_joint_total(self):
        with self.assertRaisesRegex(s.Stop, 'joint total'):
            s.apply(state(dict(KDB, funding_plan={'planned_joint_commitment_total_krw': 99})), sup([AMOUNT]))

    def test_adds_a_program_once(self):
        out, report = s.apply(state(KDB), sup(programs=[NEW]))
        self.assertEqual(report['added'], ['koreapost-1'])
        _, again = s.apply(out, sup(programs=[NEW]))
        self.assertEqual(again['added_stored'], ['koreapost-1'])

    def test_a_withdrawn_program_never_comes_back(self):
        with self.assertRaisesRegex(s.Stop, 'withdrawn'):
            s.apply(state(KDB, withdrawn=['koreapost-1']), sup(programs=[NEW]))

    def test_the_same_notice_under_another_id_stops(self):
        with self.assertRaisesRegex(s.Stop, 'another id'):
            s.apply(state(dict(NEW, id='koreapost-2')), sup(programs=[NEW]))

    def test_an_existing_program_with_another_shown_value_stops_and_shows_both(self):
        with self.assertRaisesRegex(s.Stop, 'other shown values.*title: store "x" / supplement null'):
            s.apply(state(dict(NEW, title='x')), sup(programs=[NEW]))
        shown = dict(NEW, title='T', display_title='T', commitment_amount_krw=165, commitment_label='165억원',
                     deadline='2027-02-10T16:00:00+09:00', manager_count_label='8개사', status='모집 공고')
        for field, other in (('commitment_amount_krw', 160), ('commitment_label', '160억원'),
                             ('deadline', '2027-02-10T15:00:00+09:00'), ('manager_count_label', '7개사'),
                             ('status', '접수 마감'), ('display_title', 'U'),
                             ('events', [{'url': 'https://x/3'}, {'url': 'https://x/4'}]),
                             # 2027-01-01: each of these is on the program page too
                             ('events', [{'url': 'https://x/3', 'date': '2027-01-02'}]),
                             ('segments', [{'name': '크레딧', 'amount_krw': 100}]),
                             ('fund_target_label', '최소 500억원'), ('per_fund_amount_krw', 50),
                             ('selected_gps', [{'name': '가나다파트너스'}]), ('summary', '다른 요약'),
                             ('schedule_stages', [{'stage': 'deadline', 'date': '2027-02-10'}])):
            with self.subTest(field=field), self.assertRaisesRegex(s.Stop, r'other shown values.*(store|supplement)'):
                s.apply(state(dict(shown, **{field: other})), sup(programs=[shown]))

    def test_the_store_wins_when_only_unseen_values_differ_and_the_line_comes_back_later(self):
        line = dict(NEW, title='T', review_evidence={'note': {'quote': '짧은 구절'}})
        stored = dict(line, review_evidence={'note': {'quote': '짧은 구절과 그 뒤에 더 긴 구절'}}, checked_at='2027-01-01')
        out, report = s.apply(state(KDB, stored), sup(programs=[line]))
        self.assertEqual(report['added'], [])
        self.assertEqual(report['yielded'], [{'program_id': 'koreapost-1', 'unseen_differences': ['checked_at', 'review_evidence']}])
        self.assertEqual([p for p in out['data']['programs'] if p['id'] == 'koreapost-1'], [stored])
        # The next store has lost the program: the supplement line is used again.
        out, report = s.apply(state(KDB), sup(programs=[line]))
        self.assertEqual((report['added'], report['yielded']), (['koreapost-1'], []))
        self.assertEqual(out['data']['programs'][-1], line)

    def test_a_hidden_value_leaves_the_build_copy_only(self):
        hide = {'program_id': 'kdb-1', 'field': 'funding_plan', 'key': 'lead_institution_own_planned_krw', 'expected': 20}
        base = state(dict(KDB, funding_plan={'planned_joint_commitment_total_krw': 120, 'lead_institution_own_planned_krw': 20}))
        out, report = s.apply(base, sup(hides=[hide]))
        self.assertNotIn('lead_institution_own_planned_krw', out['data']['programs'][0]['funding_plan'])
        self.assertIn('lead_institution_own_planned_krw', base['data']['programs'][0]['funding_plan'])
        self.assertEqual(report['hidden'], [['kdb-1', 'funding_plan', 'lead_institution_own_planned_krw']])
        with self.assertRaisesRegex(s.Stop, 'expected'):
            s.apply(state(dict(KDB, funding_plan={'lead_institution_own_planned_krw': 21})), sup(hides=[hide]))
        _, report = s.apply(state(KDB), sup(hides=[hide]))
        self.assertEqual(report['hidden_absent'], [['kdb-1', 'funding_plan', 'lead_institution_own_planned_krw']])

    def test_only_what_a_reader_sees_is_compared_for_sources_and_managers(self):
        gp = {'program_id': 'ibk-1', 'field': 'selected_gps', 'kind': 'batch1_review', 'stored_value': [],
              'value': [{'name': 'A파트너스', 'id': 'g1', 'source_url': 'u'}]}
        stored_gp = [{'name': 'A파트너스', 'id': 'g1', 'page_key': 'g1', 'source_url': 'u'}]
        ev = {'program_id': 'ibk-1', 'field': 'extraction_evidence', 'kind': 'hand_fix', 'stored_value': {},
              'value': {'pe': [{'quote': 'PE|700', 'method': '표 4x6', 'sha256': 'x'}]}}
        stored_ev = {'pe': [{'quote': 'PE|700', 'method': '표 칸', 'sha256': 'x'}]}
        out, report = s.apply(state(dict(IBK, selected_gps=stored_gp, extraction_evidence=stored_ev)), sup([gp, ev]))
        self.assertEqual(len(report['stored']), 2)
        self.assertEqual(out['data']['programs'][0]['selected_gps'], stored_gp)
        for other in ({'selected_gps': [dict(stored_gp[0], name='B파트너스')]},
                      {'extraction_evidence': {'pe': [{'quote': 'PE|800', 'method': '표 4x6'}]}}):
            with self.assertRaisesRegex(s.Stop, 'says otherwise'):
                s.apply(state(dict(IBK, **other)), sup([gp, ev]))

    def test_an_empty_text_and_a_missing_cell_look_the_same(self):
        stage = {'date': '2026-08-20', 'label': '선정 결과', 'stage': 'selection', 'source_url': 'u'}
        entry = {'program_id': 'kdb-1', 'field': 'schedule_stages', 'kind': 'batch1_review', 'stored_value': [],
                 'value': [dict(stage, detail='')]}
        _, report = s.apply(state(dict(KDB, schedule_stages=[dict(stage)])), sup([entry]))
        self.assertEqual(report['stored'], [['kdb-1', 'schedule_stages']])
        for stored in (dict(stage, detail='1곳'), dict(stage, detail=None)):
            with self.subTest(stored=stored), self.assertRaisesRegex(s.Stop, 'says otherwise'):
                s.apply(state(dict(KDB, schedule_stages=[stored])), sup([entry]))

    def test_only_if_stored_applies_on_the_exact_text_only(self):
        word = {'program_id': 'ibk-1', 'field': 'commitment_label', 'kind': 'public_wording', 'only_if_stored': True,
                'value': '2,000억원 이내', 'stored_value': '2,000억원 이내 (PE·VC 합계)'}
        out, _ = s.apply(state(dict(IBK, commitment_label='2,000억원 이내 (PE·VC 합계)')), sup([word]))
        self.assertEqual(out['data']['programs'][0]['commitment_label'], '2,000억원 이내')
        for other in (None, '', '2,000억원 (PE·VC 합계)'):
            with self.subTest(other=other), self.assertRaisesRegex(s.Stop, 'says otherwise'):
                s.apply(state(dict(IBK, commitment_label=other)), sup([word]))


class Load(unittest.TestCase):
    def write(self, data):
        folder = tempfile.mkdtemp()
        path = Path(folder) / 'supplement.json'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return path

    def entry(self, **change):
        return {**SCOPE, 'class': '나', 'until': 'reason', 'evidence': [{'source_url': 'https://x/2', 'quote': 'q'}], **change}

    def test_a_good_file_loads(self):
        self.assertEqual(len(s.load(self.write(sup([self.entry()])))['fields']), 1)

    def test_entries_without_class_reason_or_source_are_refused(self):
        for bad in ({'class': None}, {'until': ' '}, {'class': '라'}, {'evidence': []}, {'evidence': [{'source_url': 'http://x'}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                s.load(self.write(sup([self.entry(**bad)])))

    def test_personal_contacts_are_refused(self):
        for text in ('담당 02-123-4567', 'a.b@fund.or.kr'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'contact'):
                s.load(self.write(sup([self.entry(value=text)])))


class PublicFile(unittest.TestCase):
    def write(self, data):
        path = Path(tempfile.mkdtemp()) / 'supplement.json'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return path

    def entry(self, **change):
        return {**SCOPE, 'class': '나', 'until': '12/31 결정', 'evidence': [{'source_url': 'https://www.kdb.co.kr/a', 'quote': 'PE|700'}], **change}

    def test_a_quote_from_a_site_the_project_does_not_quote_is_refused(self):
        for url in ('https://www.kamco.or.kr/portal/bbs/view.do?bIdx=1', 'https://m.sema.or.kr/a', 'https://www.thebell.co.kr/x'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'does not quote'):
                s.load(self.write(sup([self.entry(evidence=[{'source_url': url, 'quote': '총 1,000억원'}])])))
            program = {'id': 'kamco-1', 'institution_id': 'kamco', 'events': [{'url': url}],
                       'extraction_evidence': {'total': [{'source_url': url, 'quote': '총 1,000억원'}]}}
            with self.subTest(url=url, program=True), self.assertRaisesRegex(ValueError, 'does not quote.*programs'):
                s.load(self.write(sup([self.entry()], programs=[program])))
        with self.assertRaisesRegex(ValueError, 'quote without an address'):
            s.load(self.write(sup([self.entry(value={'total': [{'quote': '총 1,000억원'}]})])))
        self.assertEqual(len(s.load(self.write(sup([self.entry()])))['fields']), 1)

    def test_internal_roles_and_paths_are_refused(self):
        for text in ('CEO 12/31', '운영팀 확인', 'claude/lp-store-kept-values', '/Users/x/notes', 'Claude 검토'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'internal'):
                s.load(self.write(sup([self.entry(until=text)])))

    def test_a_stored_value_that_still_holds_the_quote_counts_as_stored(self):
        quote = '투자기구 ▪ 벤처투자조합'
        stored = {'mixed_scope': [{'source_url': 'https://www.kgrowth.or.kr/n', 'quote': quote, 'method': 'a'}]}
        kept = {'mixed_scope': [{'source_url': 'https://www.kgrowth.or.kr/n', 'method': 'b',
                                 'quote_sha256': hashlib.sha256(quote.encode('utf-8')).hexdigest()}]}
        entry = {'program_id': 'ibk-1', 'field': 'extraction_evidence', 'kind': 'hand_fix', 'stored_value': None, 'value': kept}
        _, report = s.apply(state(dict(IBK, extraction_evidence=stored)), sup([entry]))
        self.assertEqual(report['stored'], [['ibk-1', 'extraction_evidence']])
        other = {'mixed_scope': [{'source_url': 'https://www.kgrowth.or.kr/n', 'quote': quote + ' 외'}]}
        with self.assertRaisesRegex(s.Stop, 'says otherwise'):
            s.apply(state(dict(IBK, extraction_evidence=other)), sup([entry]))
        old = {'total': [{'source_url': 'https://www.ibk.co.kr/f', 'quote': '총 2,000억원 이내'}]}
        entry = dict(entry, stored_value=s.fingerprint(old))
        out, report = s.apply(state(dict(IBK, extraction_evidence=old)), sup([entry]))
        self.assertEqual(report['applied'], [['ibk-1', 'extraction_evidence']])
        program = {'id': 'kamco-1', 'institution_id': 'kamco', 'events': [{'url': 'https://x/9'}],
                   'extraction_evidence': {'total': [{'source_url': 'https://www.kamco.or.kr/a', 'quote': quote}]}}
        _, report = s.apply(state(program), sup(programs=[s.fingerprint(program)]))
        self.assertEqual(report['added_stored'], ['kamco-1'])


class TheReviewedFile(unittest.TestCase):
    def test_it_holds_what_was_decided(self):
        data = s.load()
        added = {a['program']['id'] for a in data['programs']}
        self.assertEqual(len(added), 11)
        self.assertIn('kgrowth-2026-tech-7-ecosystem', added)
        withdrawn = {w['program_id'] for w in json.loads((s.ENTRIES.parent / 'lp_program_withdrawals.json').read_text(encoding='utf-8'))['withdrawals']}
        self.assertFalse(added & withdrawn)
        self.assertTrue({'ibk-2024-c9b6a442662014b6', 'kexim-2026-cd0f5e73635aca54'} <= withdrawn)
        self.assertEqual(sum(f['kind'] == 'kdb_joint_total' for f in data['fields']), 11)
        self.assertEqual(len(data['screen_hide']), 5)
        words = [f for f in data['fields'] if f['kind'] == 'public_wording']
        self.assertEqual(len(words), 3)
        self.assertTrue(all(f.get('only_if_stored') for f in words))

    def test_it_has_all_66_lines_and_the_stored_ones_count_as_stored(self):
        # decided 2027-01-02: the same 49 fields as the notes copy, so a store that loses a value still builds
        # the reviewed one. With programs, hides and the reported allowance: 66 lines, as the notes copy.
        data = s.load()
        self.assertEqual(len(data['fields']), 49)
        self.assertEqual(len(data['fields']) + len(data['programs']) + len(data['screen_hide'])
                         + len(data['reported_new_allowed']), 66)
        self.assertEqual(len({(f['program_id'], f['field']) for f in data['fields']}), 49)
        self.assertEqual(sum(f.get('class') == '가' for f in data['fields']), 23)

    def test_a_store_that_lost_the_six_fields_builds_the_same_values(self):
        data = s.load()
        by_id = {}
        for f in data['fields']:
            program = by_id.setdefault(f['program_id'], {'id': f['program_id'], 'institution_id': f['program_id'].split('-')[0]})
            program[f['field']] = copy.deepcopy(f['value'])
        full, report = s.apply(state(*by_id.values()), data)
        self.assertEqual((len(report['stored']), len(report['applied'])), (49, 0))
        lost = {('kdb-2026-a5ceeffdc12a3ed1', 'commitment_amount_krw'), ('kdb-2026-a5ceeffdc12a3ed1', 'commitment_label'),
                ('kdb-2026-a5ceeffdc12a3ed1', 'extraction_evidence'), ('ibk-2025-18fd0388efb1dbc2', 'asset_scope'),
                ('ibk-2026-bc3a60706f5f1e6a', 'asset_scope'), ('ibk-2026-bc3a60706f5f1e6a', 'commitment_label')}
        for pid, field in lost:
            by_id[pid].pop(field)
        cut, report = s.apply(state(*by_id.values()), data)
        self.assertEqual({tuple(x) for x in report['applied']}, lost)
        self.assertEqual(cut['data']['programs'], full['data']['programs'])


# Newer notices (2027-01-01): notices attached after the day the supplement was reviewed against (12/29).
ORIG = 'https://x/ibk-notice'
CORR = 'https://x/ibk-correction'
DEADLINE = {'program_id': 'ibk-2', 'field': 'deadline', 'kind': 'batch1_review',
            'value': '2026-12-28T15:00:00+09:00', 'stored_value': None}


def ibk2(deadline=None, source=None, corrected=True):
    events = [{'type': '모집 공고', 'date': '2026-12-04', 'url': ORIG, 'title': '혁신펀드 모집 공고'}]
    if corrected:
        events.append({'type': '모집 공고', 'date': '2027-01-05', 'url': CORR, 'title': '[정정] 혁신펀드 모집 공고'})
    p = {'id': 'ibk-2', 'institution_id': 'ibk', 'deadline': deadline, 'events': events}
    if source:
        p['extraction_evidence'] = {'deadline': [{'quote': '2027.01.08 15:00', 'sha256': '0' * 64, 'source_url': source}]}
    return p


class NewerNotice(unittest.TestCase):
    def test_a_value_read_from_the_correction_is_shown_and_written(self):
        out, report = s.apply(state(ibk2('2027-01-08T15:00:00+09:00', CORR)), sup([DEADLINE]))
        self.assertEqual(out['data']['programs'][0]['deadline'], '2027-01-08T15:00:00+09:00')
        self.assertEqual(report['applied'], [])
        self.assertEqual([(n['program'], n['field'], n['new']) for n in out['data']['review_notices']],
                         [('ibk-2', 'deadline', '2027-01-08T15:00:00+09:00')])

    def test_a_value_not_from_the_correction_follows_the_old_rule_and_is_written(self):
        out, _ = s.apply(state(ibk2(None)), sup([DEADLINE]))
        self.assertEqual(out['data']['programs'][0]['deadline'], DEADLINE['value'])
        self.assertIn('못 읽었거나', out['data']['review_notices'][0]['why'])
        for source in (ORIG, 'https://x/file.pdf'):
            with self.assertRaises(s.Stop):
                s.apply(state(ibk2('2027-01-08T15:00:00+09:00', source)), sup([DEADLINE]))

    def test_newer_is_by_type(self):
        # 1/1 검수: 종류가 정정 공고면 제목에 정정이 없어도 새 글, 결과 글은 제목에 [재공고]가 있어도 아님.
        p = ibk2('2027-01-08T15:00:00+09:00', CORR, corrected=False)
        p['events'].append({'type': '정정 공고', 'date': '2027-01-05', 'url': CORR, 'title': '혁신펀드 공고'})
        out, _ = s.apply(state(p), sup([DEADLINE]))
        self.assertEqual(out['data']['programs'][0]['deadline'], '2027-01-08T15:00:00+09:00')
        self.assertEqual(len(out['data']['review_notices']), 1)
        p = ibk2(None, corrected=False)
        p['events'].append({'type': '접수 현황', 'date': '2027-01-05', 'url': 'https://x/c', 'title': '【접수현황】[재공고] 접수 현황'})
        out, _ = s.apply(state(p), sup([DEADLINE]))
        self.assertEqual(out['data']['review_notices'], [])

    def test_no_newer_notice_writes_nothing(self):
        out, report = s.apply(state(ibk2(None, corrected=False)), sup([DEADLINE]))
        self.assertEqual((out['data']['review_notices'], report['newer']), ([], []))

    def test_a_result_post_or_an_attachment_over_the_board_is_not_a_newer_notice(self):
        # 산재 2023: the attachment's '총 2,000억원' over the board summary's '이내' still wins.
        label = {'program_id': 'moel-1', 'field': 'list_commitment_label', 'kind': 'public_wording', 'only_if_stored': True,
                 'value': None, 'stored_value': '총 2,000억원 이내'}
        moel = {'id': 'moel-1', 'institution_id': 'moel_iaci', 'list_commitment_label': '총 2,000억원 이내',
                'events': [{'type': '모집 공고', 'date': '2023-09-01', 'url': 'https://x/m', 'title': '모집 공고'},
                           {'type': '선정 결과', 'date': '2027-01-06', 'url': 'https://x/r', 'title': '선정 결과'}]}
        out, _ = s.apply(state(moel), sup([label]))
        self.assertIsNone(out['data']['programs'][0]['list_commitment_label'])
        self.assertEqual(out['data']['review_notices'], [])

    def test_an_unknown_review_base_stops(self):
        with self.assertRaises(s.Stop):
            s.apply(state(KDB), dict(sup([AMOUNT]), base_run='other'))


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
        for kind, title, same_day, expected in NEWER_SAMPLES:
            p = ibk2(None, corrected=False)
            p['events'].append({'type': kind, 'date': '2026-12-29' if same_day else '2027-01-05', 'url': CORR, 'title': title})
            out, _ = s.apply(state(p), sup([DEADLINE]))
            with self.subTest(kind=kind, title=title, same_day=same_day):
                self.assertEqual(bool(out['data']['review_notices']), expected)


# 묶음(1/1 결정): 과기공 2025처럼 정정 글로 총액이 바뀐 경우
SEMA_ORIG, SEMA_CORR = 'https://x/sema-notice', 'https://x/sema-correction'


def sema(**extra):
    p = {'id': 'sema-1', 'institution_id': 'sema', 'commitment_amount_krw': 150_000_000_000, 'commitment_label': '총 1,500억원',
         'per_fund_amount_krw': 200_000_000_000, 'manager_count': 1,
         'segments': [{'name': '기존', 'amount_krw': 240_000_000_000}],
         'deadline': None,
         'extraction_evidence': {'total': [{'quote': '총 1,500억원', 'sha256': '0' * 64, 'source_url': SEMA_CORR}],
                                 'per_fund': [{'quote': '2,000억', 'sha256': '0' * 64, 'source_url': SEMA_ORIG}]},
         'events': [{'type': '모집 공고', 'date': '2025-04-10', 'url': SEMA_ORIG, 'title': '선정계획 공고'},
                    {'type': '모집 공고', 'date': '2027-01-05', 'url': SEMA_CORR, 'title': '[정정] 선정계획 공고'}]}
    p.update(extra)
    return p


SEMA_FIELDS = [
    {'program_id': 'sema-1', 'field': 'commitment_amount_krw', 'kind': 'batch1_review', 'value': 120_000_000_000, 'stored_value': None},
    {'program_id': 'sema-1', 'field': 'segments', 'kind': 'batch1_review',
     'value': [{'name': '가', 'amount_krw': 60_000_000_000}, {'name': '나', 'amount_krw': 60_000_000_000}], 'stored_value': None},
    {'program_id': 'sema-1', 'field': 'manager_count_label', 'kind': 'batch1_review', 'value': '2개사', 'stored_value': None},
    {'program_id': 'sema-1', 'field': 'deadline', 'kind': 'batch1_review', 'value': '2025-05-02T18:00:00+09:00', 'stored_value': None},
]


class Groups(unittest.TestCase):
    def test_a_moved_total_keeps_the_amount_group_off_and_clears_stale_amounts(self):
        out, report = s.apply(state(sema()), sup(SEMA_FIELDS))
        p = out['data']['programs'][0]
        self.assertEqual(p['commitment_amount_krw'], 150_000_000_000)
        self.assertNotIn('per_fund_amount_krw', p)          # the misread 2,000억 does not come back
        self.assertNotIn('segments', p)                      # old leagues summing to 2,400억 are off
        self.assertNotIn('manager_count_label', p)           # the amount group's supplement stays off
        self.assertEqual(p['deadline'], '2025-05-02T18:00:00+09:00')   # another group keeps its supplement
        lines = {(n['field'], n['why'].split('(')[0][:6]) for n in out['data']['review_notices']}
        # The deadline (another group) is put on but written too, as every field is once a newer notice came.
        self.assertEqual({f for f, _ in lines}, {'commitment_amount_krw', 'segments', 'manager_count_label', 'per_fund_amount_krw', 'deadline'})
        self.assertTrue(all(set(n) == {'program', 'field', 'old', 'new', 'why'} for n in out['data']['review_notices']))

    def test_amounts_that_fit_the_new_total_or_come_from_the_correction_stay(self):
        fit = sema(per_fund_amount_krw=150_000_000_000, segments=[{'name': '가', 'amount_krw': 150_000_000_000}])
        out, _ = s.apply(state(fit), sup(SEMA_FIELDS))
        p = out['data']['programs'][0]
        self.assertEqual((p['per_fund_amount_krw'], p['segments'][0]['amount_krw']), (150_000_000_000, 150_000_000_000))
        read = sema(extraction_evidence=dict(sema()['extraction_evidence'],
                                             per_fund=[{'quote': 'x', 'sha256': '0' * 64, 'source_url': SEMA_CORR}],
                                             pe_segments=[{'quote': 'x', 'sha256': '0' * 64, 'source_url': SEMA_CORR}]))
        out, _ = s.apply(state(read), sup(SEMA_FIELDS))
        p = out['data']['programs'][0]
        self.assertEqual((p['per_fund_amount_krw'], p['segments'][0]['amount_krw']), (200_000_000_000, 240_000_000_000))

    def test_without_a_moved_value_the_groups_change_nothing(self):
        unread = sema(commitment_amount_krw=None, segments=None, extraction_evidence={})
        out, report = s.apply(state(unread), sup(SEMA_FIELDS))
        p = out['data']['programs'][0]
        self.assertEqual((p['commitment_amount_krw'], p['manager_count_label']), (120_000_000_000, '2개사'))
        self.assertEqual(p['per_fund_amount_krw'], 200_000_000_000)
        # A stored value that differs and was not read from the correction still stops, as before.
        with self.assertRaises(s.Stop):
            s.apply(state(sema(commitment_amount_krw=None, extraction_evidence={})), sup(SEMA_FIELDS))


if __name__ == '__main__':
    unittest.main()
