"""Replay the 2020 Growth Support (3rd year) KDB-led leagues from the KDB press board.

The 2020 Growth Support plan (policy contributions 8,800억원) was jointly announced
by KDB and K-Growth. KDB led the mid-cap, scale-up growth (large VC / general) and
rookie leagues; K-Growth led the scale-up innovation league (a mixed VC/PE league
held on its own board). The notice board no longer keeps 2020, so the four stage
press releases (recruitment, applications, screening, final selection) and their
HWP text are retained by the history collector's kdb_press channel. The offered
vehicles include both PEFs and VC partnerships, so this is a large-LP
`PE·VC 공동 모집` (combined amount, no per-manager PE/VC split; 2026-11-12 decision).
"""

from datetime import date
import hashlib
import json
import re

try:
    from . import collect_lp_institution_boards as boards
    from . import lp_board_adapters_banks as banks
    from . import lp_kdb_materials_history_import as materials
    from .lp_history_notices import GROWTH_2020_IMPORT_KIND as IMPORT_KIND, GROWTH_2020_KIND as NOTICE_KIND
    from .lp_notice_publication import _refresh
    from .lp_notice_triage import compact
except ImportError:
    import collect_lp_institution_boards as boards
    import lp_board_adapters_banks as banks
    import lp_kdb_materials_history_import as materials
    from lp_history_notices import GROWTH_2020_IMPORT_KIND as IMPORT_KIND, GROWTH_2020_KIND as NOTICE_KIND
    from lp_notice_publication import _refresh
    from lp_notice_triage import compact


BUNDLE_KIND = 'lp_kdb_growth_support_2020_press_v1'
TITLE_FRAGMENT = '2020년성장지원펀드'
_CONFIG = {'institution_id': 'kdb', 'listing_url': banks.KDB_PRESS_BOARD, 'search_terms': ['성장지원펀드'], 'pages': 1}
_IDENTITY = {'target_institution_id': 'kdb', 'fund': '성장지원펀드', 'year': '2020', 'round': '3차년도',
             'track': '산업은행 주관 중견·스케일업 성장·루키'}
_STAGES = {
    'recruitment': ('모집 공고', '2020년성장지원펀드출자사업공고'),
    'applications': ('접수 결과', '2020년성장지원펀드운용사선정」에49개운용사지원'),
    'screening': ('1차 심사 결과', '2020년성장지원펀드」서류심사결과발표'),
    'selection': ('선정 결과', '2020년성장지원펀드18개위탁운용사최종선정'),
}
# The KDB-led leagues, in the order every 2020 table lists them.
_LEAGUES = ('중견', '스케일업 성장 대형VC', '스케일업 성장 일반', '스케일업 혁신', '루키')
_KDB_LEAGUES = ('중견', '스케일업 성장 대형VC', '스케일업 성장 일반', '루키')
_MONEY = r'(\d{1,2},\d{3}|\d{3})'
_COUNT = r'(\d{1,2}(?:~\d{1,2})?)'


def source_key(url):
    return materials.source_key(url)


def _role(title):
    roles = [role for role, (_, fragment) in _STAGES.items() if fragment in compact(title)]
    if len(roles) != 1:
        raise ValueError('산업은행 2020 성장지원 보도자료의 단계 불일치')
    return roles[0]


def validate_retained_notice(notice, checked_at):
    if notice.get('history_import') != NOTICE_KIND or notice.get('institution_id') != 'kdb':
        raise ValueError('산업은행 2020 성장지원 보도자료 원문 종류 불일치')
    role = _role(notice['title'])
    if notice['event_type'] != _STAGES[role][0] or not notice['date'].startswith('2020-'):
        raise ValueError('산업은행 2020 성장지원 보도자료의 단계·연도 불일치')
    if notice.get('attachment_bytes'):
        raise ValueError('보존 보도자료는 첨부 원본 바이트를 두지 않음')
    texts = notice.get('attachment_texts') or {}
    if (len(texts) != 1 or set(texts) != set(notice.get('attachment_hashes') or {})
            or not all(re.fullmatch(r'[a-f0-9]{64}', sha) for sha in notice['attachment_hashes'].values())
            or not all(a['name'].endswith('.hwp') for a in notice['attachments'])
            or 'kdb산업은행홍보실공보팀' not in compact(next(iter(texts.values()))[:160])):
        raise ValueError('산업은행 2020 성장지원 보도자료 HWP 첨부·머리말 불일치')
    validated = boards.validate_notice(notice, checked_at, _CONFIG, history_listing=True,
                                       require_attachment_bytes=False)
    validated['history_import'] = NOTICE_KIND
    return validated


def _read(source, checked_at):
    history = source['history']
    if (history.get('kind') != 'lp_institution_history_v1' or history.get('channel') != 'kdb_press'
            or history.get('institution_id') != 'kdb' or history.get('title_contains') != TITLE_FRAGMENT
            or history['window']['start'] != '2020-01-01' or history.get('holds') or len(history['notices']) != len(_STAGES)):
        raise ValueError('산업은행 2020 성장지원 보도자료 수집 묶음 형식 불일치')
    notices, texts = {}, {}
    for raw in history['notices']:
        n = json.loads(json.dumps(raw, ensure_ascii=False))
        listing = n['discovery_provenance']['listing']
        n['discovery_provenance']['listing'] = history['listing_receipts'][listing['sha256']]
        role = _role(n['title'])
        if role in notices:
            raise ValueError('산업은행 2020 성장지원 보도자료 단계 중복')
        n.pop('history_title_scope', None)
        n.update({'history_import': NOTICE_KIND, 'event_type': _STAGES[role][0]})
        notices[role] = validate_retained_notice(n, checked_at)
        texts[role] = next(iter(n['attachment_texts'].values()))
    order = [notices[role]['date'] for role in _STAGES]
    if order != sorted(order) or len(set(order)) != len(order):
        raise ValueError('산업은행 2020 성장지원 모집·접수·심사·선정 날짜 순서 불일치')
    return notices, texts


def _int(value):
    return int(value.replace(',', ''))


def _bounds(label):
    low, _, high = label.partition('~')
    return int(low), int(high or low)


def _plan(text):
    """League policy contributions, manager counts and fund sizes from the recruitment release."""
    lines = '\n'.join(re.sub(r'\s+', '', line) for line in text.splitlines() if line.strip())
    row = (r'\n' + _MONEY + r'\n' + _COUNT + r'\n(\d{2})%(?:이내)?\n(' + r'\d{1,2},\d{3}|\d{3}' + r')(?:~(\d{1,2},\d{3}))?\n'
           + _MONEY)
    table = re.search(r'<2020년성장지원펀드위탁운용사선정계획\*>\n\(단위:개,억원\)\n리그\n정책출자자\n출자총액\n선정\n운용사수\n'
                      r'정책출자자\n출자비율\n펀드별\n제안규모\n조성규모\n'
                      r'중견' + row + r'\n스케일업성장\n대형VC' + row + r'\n일반' + row + r'\n스케일업혁신' + row
                      + r'\n루키' + row + r'\n합계\n' + _MONEY + r'\n' + _COUNT + r'\n' + _MONEY + r'\n', lines)
    if not table:
        raise ValueError('성장지원 2020 리그별 선정계획 표 미확인')
    values = table.groups()
    leagues = {}
    for index, name in enumerate(_LEAGUES):
        amount, count, ratio, low, high, target = values[index * 6:index * 6 + 6]
        leagues[name] = {'amount': _int(amount), 'count': count, 'ratio': int(ratio),
                         'size': (_int(low), _int(high or low)), 'target': _int(target)}
    total, count, target = _int(values[30]), values[31], _int(values[32])
    if (sum(v['amount'] for v in leagues.values()) != total or sum(v['target'] for v in leagues.values()) != target
            or tuple(map(sum, zip(*(_bounds(v['count']) for v in leagues.values())))) != _bounds(count)):
        raise ValueError('성장지원 2020 리그별 정책출자·조성규모·선정 수 합계 불일치')
    for name, league in leagues.items():
        low, high = _bounds(league['count'])
        if not (league['size'][0] <= league['size'][1] and low * league['size'][0] <= league['target'] <= high * league['size'][1]
                and 0 < league['ratio'] <= 100):
            raise ValueError('성장지원 2020 리그별 펀드 규모·출자비율 불일치')
    flat = lines.replace('\n', '')
    contributors = re.search(r'산업은행이' + _MONEY + r'억원,성장사다리펀드가' + _MONEY + r'억원,산은캐피탈이' + _MONEY
                             + r'억원,정부재정으로' + _MONEY + r'억원을출자', flat)
    if (not contributors or sum(map(_int, contributors.groups())) != total
            or '공동주관:산은(중견,스케일업성장,루키리그),성장금융(스케일업혁신리그)' not in flat
            or not all(x in flat for x in ('경영참여형사모집합투자기구', '신기술사업투자조합', '중소기업창업투자조합',
                                            '리그별투자기구선택은제한없음'))):
        raise ValueError('성장지원 2020 출자자·주관기관·PE/VC 투자기구 범위 확인 실패')
    bank, ladder, capital, fiscal = map(_int, contributors.groups())
    return leagues, total, target, {'산업은행': bank, '성장사다리펀드': ladder, '산은캐피탈': capital, '정부재정': fiscal}


def _roster(text, heading, counts):
    """The appended per-league roster, names in Korean alphabetical order."""
    lines = [re.sub(r'\s+', ' ', line).strip() for line in text.splitlines() if line.strip()]
    start = [i for i, line in enumerate(lines) if compact(line) == compact(heading)]
    if len(start) != 1 or lines[start[0] + 1:start[0] + 3] != ['리그 구분', '운용사 (가나다순)']:
        raise ValueError('성장지원 2020 명단 별첨 머리말 불일치')
    body = '\n'.join(lines[start[0] + 3:]) + '\n'
    pattern = (r'중견\n\((\d+)개사\)\n(.+?)\n스케일업 성장\n대형\nVC\n\((\d+)개사\)\n(.+?)\n일반\n\((\d+)개사\)\n(.+?)\n'
               r'스케일업 혁신\n\((\d+)개사\)\n(.+?)\n루키\n\((\d+)개사\)\n(.+?)\n\Z')
    found = re.fullmatch(pattern, body, re.S)
    if not found:
        raise ValueError('성장지원 2020 리그별 명단 형식 불일치')
    roster = {}
    for index, name in enumerate(_LEAGUES):
        declared, names = int(found[index * 2 + 1]), found[index * 2 + 2].split('\n')
        if declared != len(names) or declared != counts[name] or len(set(names)) != len(names) \
                or not all(re.fullmatch(r'[가-힣]+(?:/[가-힣]+)?', n) for n in names):
            raise ValueError('성장지원 2020 리그별 명단 수·운용사명 불일치')
        roster[name] = names
    return roster


def _stage_counts(text, label):
    lines = [re.sub(r'\s+', '', line) for line in text.splitlines() if line.strip()]
    flat = '\n'.join(lines)
    found = re.search(r'\n' + label + r'\n' + r'\n'.join([r'(\d+)'] * 6) + r'\n', flat)
    if not found:
        raise ValueError(f'성장지원 2020 {label} 리그별 수 미확인')
    values = list(map(int, found.groups()))
    if sum(values[:5]) != values[5]:
        raise ValueError(f'성장지원 2020 {label} 합계 불일치')
    return dict(zip(_LEAGUES, values[:5])), values[5]


def project(source, current_programs, checked_at):
    if (not isinstance(source, dict) or set(source) != {'kind', 'institution_id', 'collection_run', 'history'}
            or source['kind'] != BUNDLE_KIND or source['institution_id'] != 'kdb'
            or not re.fullmatch(r'[1-9]\d{6,12}', str(source['collection_run']))):
        raise ValueError('성장지원 2020 가져오기 원문 형식 불일치')
    notices, texts = _read(source, checked_at)
    leagues, total, target, contributors = _plan(texts['recruitment'])
    flat = {role: compact(text) for role, text in texts.items()}
    # Every later release repeats the same policy contributions per league.
    amounts = '\n'.join(f"{leagues[name]['amount']:,}" for name in _LEAGUES) + f'\n{total:,}'
    for role, label in (('screening', '정책출자규모'), ('selection', '정책출자')):
        lines = '\n'.join(re.sub(r'\s+', '', line) for line in texts[role].splitlines() if line.strip())
        if f'\n{label}\n{amounts}\n' not in lines:
            raise ValueError('성장지원 2020 후속 보도자료의 리그별 정책출자 불일치')
    if ('선정주관:산업은행(중견·스케일업성장·루키리그),성장금융(스케일업혁신리그)' not in flat['applications']
            or '3월6일(금)마감한「2020년성장지원펀드위탁운용사선정」제안서접수결과' not in flat['applications']):
        raise ValueError('성장지원 2020 접수 마감·주관 확인 실패')
    applied, applied_total = _stage_counts(texts['screening'], '지원접수')
    screened_counts, screened_total = _stage_counts(texts['screening'], '서류통과')
    selected_counts, selected_total = _stage_counts(texts['selection'], '선정운용사')
    if (f'총{applied_total}개운용사가신청' not in flat['applications'] or f'총{selected_total}개사가최종선정' not in flat['selection']
            or f'지원한{applied_total}개운용사중{screened_total}개사가통과' not in flat['screening']):
        raise ValueError('성장지원 2020 접수·서류·선정 총수 불일치')
    screened = _roster(texts['screening'], '< 2020년 성장지원펀드 서류심사 통과 운용사 명단 >', screened_counts)
    selected = _roster(texts['selection'], '< 2020년 성장지원펀드 위탁운용사 선정 명단 >', selected_counts)
    # One large-VC applicant (에이티넘인베스트먼트) was screened in the large-VC league and
    # selected in the general league, so a selection is checked against every screened name.
    passed = {gp for names in screened.values() for gp in names}
    for name in _LEAGUES:
        low, high = _bounds(leagues[name]['count'])
        if (not set(selected[name]) <= passed or not low <= len(selected[name]) <= high
                or not len(selected[name]) <= screened_counts[name] <= applied[name]):
            raise ValueError('성장지원 2020 선정 운용사가 서류 통과·선정계획 범위 밖')
    deadline = date(2020, 3, 6)
    if not notices['recruitment']['date'] < deadline.isoformat() < notices['applications']['date']:
        raise ValueError('성장지원 2020 모집·마감·접수 결과 일정 불일치')
    kdb = {name: leagues[name] for name in _KDB_LEAGUES}
    joint = sum(v['amount'] for v in kdb.values())
    formation = sum(v['target'] for v in kdb.values())
    low, high = map(sum, zip(*(_bounds(v['count']) for v in kdb.values())))
    names = [(league, gp) for league in _KDB_LEAGUES for gp in selected[league]]
    scope = 'PE·VC 공동 모집'
    result = notices['selection']['url']
    digest = hashlib.sha256(json.dumps(_IDENTITY, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    identifier, program_key = 'kdb-2020-' + digest[:16], 'joint:' + digest
    keys = {source_key(n['url']) for n in notices.values()}
    for old in current_programs:
        title = compact(old['title'])
        same = (old.get('joint_history_identity') == _IDENTITY or any(source_key(e['url']) in keys for e in old['events'])
                or (old['institution_id'] == 'kdb' and '성장지원' in title and '2020' in title))
        if same and (old['id'], old['institution_id'], old.get('source_program_key')) != (identifier, 'kdb', program_key):
            raise ValueError('성장지원 2020 후보가 기존 사업·원문과 겹침')
    kdb_selected = sum(len(selected[league]) for league in _KDB_LEAGUES)
    timeline = {
        'recruitment': '공동 모집 · 산업은행 주관 중견·스케일업 성장(대형VC·일반)·루키',
        'applications': f"산업은행 주관 리그 {sum(applied[n] for n in _KDB_LEAGUES)}개사 접수(전체 {applied_total}개사)",
        'screening': f"산업은행 주관 리그 {sum(screened_counts[n] for n in _KDB_LEAGUES)}개사 통과(전체 {screened_total}개사)",
        'selection': f'산업은행 주관 리그 {kdb_selected}개사 선정(전체 {selected_total}개사)',
    }
    events = [{'date': n['date'], 'type': n['event_type'], 'title': n['title'], 'url': n['url'],
               'detail': timeline[role]} for role, n in notices.items()]
    gps = [{'name': gp, 'id': 'kdb-' + hashlib.sha256(gp.encode()).hexdigest()[:16], 'asset_scope': scope, 'source_url': result}
           for _, gp in names]
    won = 10**8
    segments = [{'name': name, 'amount_krw': v['amount'] * won, 'manager_count': v['count'],
                 'fund_target_range_krw': [v['size'][0] * won, v['size'][1] * won], 'fund_target_total_krw': v['target'] * won}
                for name, v in kdb.items()]
    detail = ' · '.join(f"{name} {v['amount']:,}억원" for name, v in kdb.items())
    program = {'id': identifier, 'institution_id': 'kdb', 'institution_name': '한국산업은행',
               'title': '성장지원펀드 2020년 · 산업은행 주관 중견·스케일업 성장·루키', 'asset_scope': scope, 'status': '선정 완료',
               'source_program_key': program_key, 'joint_history_identity': dict(_IDENTITY),
               'joint_history_track_keys': list(_KDB_LEAGUES), 'business_year': '2020', 'business_round': '3차년도',
               'basic_publication': True, 'deadline': deadline.isoformat(), 'deadline_precision': 'date',
               'events': events, 'selected_gps': gps, 'gp_tracks': {gp: league for league, gp in names},
               'manager_list_sources': {'selected_gps': result}, 'segments': segments,
               'commitment_label': f'공동 정책출자 예정 {joint:,}억원', 'fund_target_label': f'{formation:,}억원',
               'manager_count_label': f'{low}~{high}개 팀',
               'commitment_detail': f'산업은행 주관 리그 정책출자 {detail}',
               'contribution_note': (f"전체 정책출자 {total:,}억원(산업은행 {contributors['산업은행']:,}억원 · 성장사다리펀드 "
                                     f"{contributors['성장사다리펀드']:,}억원 · 산은캐피탈 {contributors['산은캐피탈']:,}억원 · "
                                     f"정부재정 {contributors['정부재정']:,}억원) 중 스케일업 혁신 {leagues['스케일업 혁신']['amount']:,}억원은 "
                                     '한국성장금융이 주관합니다. 리그별 출자자 배분은 공고에 없습니다.'),
               'funding_plan': {'basis': 'joint_contributors_recruitment_plan', 'pe_annual_own_commitment_eligible': False,
                                'planned_joint_commitment_total_krw': joint * won,
                                'lead_institution_own_planned_krw': None, 'planned_formation_target_krw': formation * won}}
    _refresh(program, [], checked_at)
    return program, list(notices.values())
