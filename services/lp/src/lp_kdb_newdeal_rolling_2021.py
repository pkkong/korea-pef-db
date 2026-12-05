"""Replay the 2021 rolling (수시) Policy New Deal KDB-led leagues.

The 2021 rolling Policy New Deal recruitment (공고 2021-04-23, 접수 마감 5/18 16:00)
was announced jointly by KDB and K-Growth. KDB's own notice board no longer keeps
2021, so the stage facts come from the KDB press board (kdb_press history
collection): recruitment 167460, applications 167708, screening 167915 and final
selection 168078. Those releases carry the league plan per enterprise field, the
application/screening/selection rosters and each manager's vehicle (PE/VC), but
not which institution led each league.

The lead split comes from K-Growth's own recruitment notice (idx=482), retained in
the pinned 2020~2022 K-Growth history bundle (run 43673216359): its body says the
KDB-led part is the 투자제안형 1,200억원/250억원 funds (정시보완 1,200억원 with
지역뉴딜·뉴딜루키 250억원 funds), and its plan table gives that part's
contributions (정책 1,810억원 + IBK뉴딜펀드 200억원), 4,600억원 formation and 3/4
managers. The listing row and body text are bound to the pinned bundle; every
number used is cross-checked against the KDB press releases. The vehicles offered
include PEFs and VC partnerships, so this is a large-LP `PE·VC 공동 모집`
(combined amount, no per-manager PE/VC inference; 2026-11-12 decision).
K-Growth's 정시보완 500억원 league and the infrastructure fund stay out.
"""

from datetime import date
import base64
import hashlib
import html
import json
import re

try:
    from . import collect_lp_institution_boards as boards
    from . import lp_board_adapters_banks as banks
    from . import lp_kdb_materials_history_import as materials
    from .lp_history_notices import NEWDEAL_ROLLING_2021_IMPORT_KIND as IMPORT_KIND, NEWDEAL_ROLLING_2021_KIND as NOTICE_KIND
    from .lp_notice_publication import _refresh
    from .lp_notice_triage import compact
except ImportError:
    import collect_lp_institution_boards as boards
    import lp_board_adapters_banks as banks
    import lp_kdb_materials_history_import as materials
    from lp_history_notices import NEWDEAL_ROLLING_2021_IMPORT_KIND as IMPORT_KIND, NEWDEAL_ROLLING_2021_KIND as NOTICE_KIND
    from lp_notice_publication import _refresh
    from lp_notice_triage import compact


BUNDLE_KIND = 'lp_kdb_newdeal_rolling_2021_press_v1'
TITLE_FRAGMENT = '뉴딜펀드'
# The K-Growth 2020~2022 history bundle (branch lp-history-bundles-kgrowth, run 43673216359).
KGROWTH_RUN = 43673216359
KGROWTH_BUNDLE_SHA256 = 'a5b4c1d35660dbbbcd376149e6856814e4405242452a5dc63458b9a3d5bca97b'
KGROWTH_NOTICE_URL = 'https://www.kgrowth.or.kr/notice_view.asp?idx=482&str_type=1&tab=1'
_CONFIG = {'institution_id': 'kdb', 'listing_url': banks.KDB_PRESS_BOARD, 'search_terms': ['뉴딜펀드'], 'pages': 1}
_IDENTITY = {'target_institution_id': 'kdb', 'fund': '정책형 뉴딜펀드', 'year': '2021', 'round': '수시',
             'track': '산업은행 주관 정시보완(1,200억원)·지역뉴딜·뉴딜루키'}
_STAGES = {
    'recruitment': ('모집 공고', '1조원규모정책형뉴딜펀드수시출자추진'),
    'applications': ('접수 결과', '정책형뉴딜펀드수시접수에28개운용사지원'),
    'screening': ('1차 심사 결과', '정책형뉴딜펀드수시서류심사에20개사통과'),
    'selection': ('선정 결과', '「정책형뉴딜펀드」수시12개운용사최종선정'),
}
# A release about the 정시 funds' formation, retained by the same title search.
_UNRELATED = ('「정책형뉴딜펀드」결성및투자순항',)
# KDB-led leagues: (label, fund size, formation target, manager count) from K-Growth's plan.
_KDB_LEAGUES = (('정시보완 1,200억원', 1200, 3600, 3), ('지역뉴딜', 250, 500, 2), ('뉴딜루키', 250, 500, 2))
_ALL = ('정시보완 500억원', '정시보완 1,200억원', '지역뉴딜', '뉴딜루키')


def source_key(url):
    return materials.source_key(url)


def _role(title):
    if compact(title) in _UNRELATED:
        return None
    roles = [role for role, (_, fragment) in _STAGES.items() if fragment in compact(title)]
    if len(roles) != 1:
        raise ValueError('산업은행 2021 뉴딜 수시 보도자료의 단계 불일치')
    return roles[0]


def validate_retained_notice(notice, checked_at):
    if notice.get('history_import') != NOTICE_KIND or notice.get('institution_id') != 'kdb':
        raise ValueError('산업은행 2021 뉴딜 수시 보도자료 원문 종류 불일치')
    role = _role(notice['title'])
    if role is None or notice['event_type'] != _STAGES[role][0] or not notice['date'].startswith('2021-'):
        raise ValueError('산업은행 2021 뉴딜 수시 보도자료의 단계·연도 불일치')
    if notice.get('attachment_bytes'):
        raise ValueError('보존 보도자료는 첨부 원본 바이트를 두지 않음')
    texts = notice.get('attachment_texts') or {}
    if (len(texts) != 1 or set(texts) != set(notice.get('attachment_hashes') or {})
            or not all(re.fullmatch(r'[a-f0-9]{64}', sha) for sha in notice['attachment_hashes'].values())
            or not all(a['name'].endswith('.hwp') for a in notice['attachments'])
            or 'kdb산업은행홍보실공보팀' not in compact(next(iter(texts.values()))[:160])):
        raise ValueError('산업은행 2021 뉴딜 수시 보도자료 HWP 첨부·머리말 불일치')
    validated = boards.validate_notice(notice, checked_at, _CONFIG, history_listing=True,
                                       require_attachment_bytes=False)
    validated['history_import'] = NOTICE_KIND
    return validated


def _history(history, start, end):
    if (history.get('kind') != 'lp_institution_history_v1' or history.get('channel') != 'kdb_press'
            or history.get('institution_id') != 'kdb' or history.get('title_contains') != TITLE_FRAGMENT
            or not start <= history['window']['start'] < history['window']['end'] <= end):
        raise ValueError('산업은행 2021 뉴딜 수시 보도자료 수집 묶음 형식 불일치')


def _read(source, checked_at):
    histories = source['histories']
    if not isinstance(histories, list) or not 1 <= len(histories) <= 3:
        raise ValueError('산업은행 2021 뉴딜 수시 보도자료 수집 묶음 수 불일치')
    notices, texts, held = {}, {}, set()
    for history in histories:
        _history(history, '2021-04-01', '2021-07-31')
        held |= {h['url'] for h in history.get('holds') or []}
        for raw in history['notices']:
            n = json.loads(json.dumps(raw, ensure_ascii=False))
            role = _role(n['title'])
            if role is None:
                continue
            listing = n['discovery_provenance']['listing']
            n['discovery_provenance']['listing'] = history['listing_receipts'][listing['sha256']]
            if role in notices:
                raise ValueError('산업은행 2021 뉴딜 수시 보도자료 단계 중복')
            n.pop('history_title_scope', None)
            n.update({'history_import': NOTICE_KIND, 'event_type': _STAGES[role][0]})
            notices[role] = validate_retained_notice(n, checked_at)
            texts[role] = next(iter(n['attachment_texts'].values()))
    if set(notices) != set(_STAGES) or not held <= {n['url'] for n in notices.values()}:
        raise ValueError('산업은행 2021 뉴딜 수시 네 단계 보도자료 미확보')
    order = [notices[role]['date'] for role in _STAGES]
    if order != sorted(order) or len(set(order)) != len(order):
        raise ValueError('산업은행 2021 뉴딜 수시 모집·접수·심사·선정 날짜 순서 불일치')
    return notices, texts


def _kgrowth(source):
    """K-Growth's recruitment notice from the pinned bundle; listing row and body bound."""
    encoded = source['kgrowth_bundle']
    if not isinstance(encoded, str) or len(encoded) > 8 * 1024 * 1024:
        raise ValueError('성장금융 과거 원문 묶음 크기 불일치')
    raw = base64.b64decode(encoded, validate=True)
    if hashlib.sha256(raw).hexdigest() != KGROWTH_BUNDLE_SHA256 or source['kgrowth_collection_run'] != KGROWTH_RUN:
        raise ValueError('성장금융 과거 원문 묶음 지문·실행 불일치')
    bundle = json.loads(raw)
    found = [n for n in bundle['notices'] if n['url'] == KGROWTH_NOTICE_URL]
    if len(found) != 1 or bundle.get('institution_id') != 'kgrowth':
        raise ValueError('성장금융 2021 뉴딜 수시 모집 공고 미확인')
    n = found[0]
    receipt = bundle['listing_receipts'][n['discovery_provenance']['listing']['sha256']]
    page = receipt['html']
    if hashlib.sha256(page.encode()).hexdigest() != receipt['sha256']:
        raise ValueError('성장금융 공고 목록 원응답 지문 불일치')
    row = re.search(r'idx=482&amp;str_type=1&amp;tab=1">\s*(.+?)\s*</a>\s*</td>\s*<td>(\d{4}-\d{2}-\d{2})</td>', page, re.S) \
        or re.search(r'idx=482&str_type=1&tab=1">\s*(.+?)\s*</a>\s*</td>\s*<td>(\d{4}-\d{2}-\d{2})</td>', page, re.S)
    if (not row or html.unescape(row[1]).strip() != n['title'] or row[2] != n['date'] != '2021-04-23'
            or compact(n['title']) != compact('【선정공고】 「정책형 뉴딜펀드」 2021년 수시 위탁운용사 선정계획 공고')):
        raise ValueError('성장금융 2021 뉴딜 수시 모집 공고의 목록 행 불일치')
    body = compact(n['body'])
    if '한국산업은행주관사업인투자제안형(기업투자1,200억원/250억원)은한국산업은행홈페이지(공지사항)참고' not in body:
        raise ValueError('성장금융 공고 본문의 산업은행 주관 리그 미확인')
    texts = n['attachment_texts']
    if not texts or not set(texts) <= set(n['attachment_hashes']):
        raise ValueError('성장금융 공고 첨부 판독문·지문 불일치')
    return n, receipt, [compact(t) for t in texts.values()]


def _kgrowth_plan(texts):
    """KDB-led part of the plan from K-Growth's attachments (overview and enterprise notice)."""
    overview = [t for t in texts if t.startswith('『정책형뉴딜펀드』2021년수시(1조원)선정계획공고개요')]
    enterprise = [t for t in texts if t.startswith('-1-『정책형뉴딜펀드』2021년수시(기업투자)선정계획공고')]
    if len(overview) != 1 or len(enterprise) != 1:
        raise ValueError('성장금융 2021 뉴딜 수시 개요·기업투자 공고 판독문 미확인')
    overview, enterprise = overview[0], enterprise[0]
    kdb_row = '정시보완(1,200/250)5대핵심산업주1)또는자율제안(디지털·그린뉴딜)1,810200주3)2,01043.7%주4)1,200/2503/44,600산업은행지역뉴딜,뉴딜루키포함'
    kgrowth_row = '정시보완(500)5대핵심산업주1)또는자율제안(그린뉴딜)620200주3)82041.0%50042,000성장금융'
    field = '투자제안형(기업투자)시장의창의적제안수렴2,4304002,83042.8%250~1200116,600'
    fields = '주1)d.n.a.,미래차·그린모빌리티,친환경녹색산업,soc·물류디지털화,스마트제조·스마트팜'
    if not all(x in overview for x in (kdb_row, kgrowth_row, field, fields)):
        raise ValueError('성장금융 개요의 주관기관별 리그 표 불일치')
    if ('투자제안형62020041.0%50042,000성장1,81020043.7%1,200/2503/4주3)4,600산은합계2,430400116,600' not in enterprise
            or '지역뉴딜에500억원,뉴딜루키에500억원배정하며각2개사씩선정예정' not in enterprise
            or '접수일시2021년5월18일(화)16:00까지' not in enterprise
            or not all(x in enterprise for x in ('경영참여형사모집합투자기구', '신기술사업투자조합', '벤처투자조합'))):
        raise ValueError('성장금융 기업투자 공고의 산업은행 주관 리그·접수 마감·출자대상 확인 실패')
    return {'policy': 1810, 'designated': 200, 'formation': 4600, 'count': 7}


def _lines(text):
    return [re.sub(r'\s+', ' ', line).strip() for line in text.splitlines() if line.strip()]


def _members(team):
    return tuple(sorted(part.strip() for part in re.split(r'/|,', team)))


def _roster(text, heading, with_vehicle):
    """Per-league roster: {league: [(name, vehicle)]} for the four enterprise leagues."""
    lines = _lines(text)
    start = [i for i, line in enumerate(lines) if compact(line) == compact(heading)]
    if len(start) != 1:
        raise ValueError('뉴딜 수시 명단 별첨 머리말 불일치')
    body = lines[start[0] + 1:]
    stops = {'인프라투자형', '인프라투자'}
    end = next(i for i, line in enumerate(body) if line in stops)
    body, tail = body[:end], body[end:]
    marks = [('정시보완 500억원', ['정시', '보완', '500', '2,000']), ('정시보완 1,200억원', ['1,200', '3,600']),
             ('지역뉴딜', ['지역뉴딜', '500']), ('뉴딜루키', ['뉴딜루키', '500'])]
    positions = []
    for league, mark in marks:
        hit = [i for i in range(len(body)) if body[i:i + len(mark)] == mark]
        if len(hit) != 1:
            raise ValueError('뉴딜 수시 명단의 리그 머리 불일치')
        positions.append((hit[0], hit[0] + len(mark), league))
    if [p[0] for p in positions] != sorted(p[0] for p in positions):
        raise ValueError('뉴딜 수시 명단의 리그 순서 불일치')
    roster = {}
    for index, (_, after, league) in enumerate(positions):
        stop = positions[index + 1][0] if index + 1 < len(positions) else len(body)
        cells = body[after:stop]
        if cells and re.fullmatch(r'\d', cells[0]):
            cells = cells[1:]  # the planned manager count column
        entries = []
        if with_vehicle:
            if len(cells) % 2:
                raise ValueError('뉴딜 수시 명단의 운용사·투자기구 짝 불일치')
            for name, vehicle in zip(cells[::2], cells[1::2]):
                if vehicle not in ('PE', 'VC'):
                    raise ValueError('뉴딜 수시 명단의 투자기구 표기 불일치')
                entries.append((name, vehicle))
        else:
            entries = [(name, None) for name in cells]
        for name, _ in entries:
            if not all(re.fullmatch(r'[가-힣]+', part) for part in _members(name)):
                raise ValueError('뉴딜 수시 명단의 운용사명 형식 불일치')
        roster[league] = entries
    if not tail or tail[0] not in stops:
        raise ValueError('뉴딜 수시 명단 인프라 구분 미확인')
    return roster


def project(source, current_programs, checked_at):
    if (not isinstance(source, dict)
            or set(source) != {'kind', 'institution_id', 'collection_runs', 'histories',
                               'kgrowth_collection_run', 'kgrowth_bundle'}
            or source['kind'] != BUNDLE_KIND or source['institution_id'] != 'kdb'
            or not isinstance(source['collection_runs'], list)
            or not all(re.fullmatch(r'[1-9]\d{6,12}', str(run)) for run in source['collection_runs'])
            or len(source['collection_runs']) != len(source.get('histories') or [])):
        raise ValueError('2021 뉴딜 수시 가져오기 원문 형식 불일치')
    notices, texts = _read(source, checked_at)
    kgrowth_notice, _, kgrowth_texts = _kgrowth(source)
    plan = _kgrowth_plan(kgrowth_texts)
    flat = {role: compact(text) for role, text in texts.items()}
    # KDB's own releases: the same enterprise field total and the 2021-05-18 deadline.
    recruitment = '\n'.join(re.sub(r'\s+', '', line) for line in texts['recruitment'].splitlines() if line.strip())
    if ('\n기업투자주2)\n6,600\n2,430\n4,170\n36.8%\n250~1,200\n11\n' not in recruitment
            or '기업투자는정시보완(5,600억원,7개운용사),지역뉴딜(500억원,2개사),뉴딜루키(500억원,2개사)로구성' not in flat['recruitment']
            or '5월18일(화)제안서접수를마감할계획' not in flat['recruitment']
            or '5월18일(화)마감한‘정책형뉴딜펀드2021년수시위탁운용사선정’제안서접수결과,총28개운용사가지원' not in flat['applications']):
        raise ValueError('2021 뉴딜 수시 기업투자 계획·접수 마감 불일치')
    applied = _roster(texts['applications'], '정책형 뉴딜펀드 2021년 수시 위탁운용사 접수 현황', False)
    screened = _roster(texts['screening'], '< 정책형 뉴딜펀드 21년 수시 서류심사 통과 운용사 명단 >', True)
    selected = _roster(texts['selection'], '< 정책형 뉴딜펀드 2021년 수시 위탁운용사 선정 명단 >', True)
    counts = {name: len(entries) for name, entries in applied.items()}
    if (sum(counts.values()) != 27 or '6,600억원규모의투자제안형에27개운용사' not in flat['applications']
            or sum(map(len, screened.values())) != 19 or '기업투자형19개사' not in flat['screening']
            or sum(map(len, selected.values())) != 11):
        raise ValueError('2021 뉴딜 수시 접수·서류·선정 총수 불일치')
    final = (f"정시보완5,600억원({counts['정시보완 500억원'] + counts['정시보완 1,200억원']}개사지원,7개사선정),"
             f"지역뉴딜500억원({counts['지역뉴딜']}개사지원,2개사선정),뉴딜루키500억원({counts['뉴딜루키']}개사지원,2개사선정)")
    if final not in flat['selection'] or '정책출자규모\n2,430억원' not in '\n'.join(
            re.sub(r'\s+', '', line) for line in texts['selection'].splitlines()):
        raise ValueError('2021 뉴딜 수시 최종 선정 표의 리그별 지원·선정 수 불일치')
    for league, entries in selected.items():
        teams = {_members(n) for n, _ in entries}
        shortlist = {_members(n) for n, _ in screened[league]}
        if not teams <= shortlist or not shortlist <= {_members(n) for n, _ in applied[league]}:
            raise ValueError('2021 뉴딜 수시 선정 운용사가 같은 리그 서류 통과·접수 명단 밖')
    kdb_counts = {label: count for label, _, _, count in _KDB_LEAGUES}
    for label, count in kdb_counts.items():
        if len(selected[label]) != count:
            raise ValueError('2021 뉴딜 수시 산업은행 주관 리그 선정 수와 계획 불일치')
    if (sum(kdb_counts.values()) != plan['count']
            or sum(target for _, _, target, _ in _KDB_LEAGUES) != plan['formation']
            or plan['policy'] + 620 != 2430):
        raise ValueError('2021 뉴딜 수시 성장금융 개요와 산업은행 보도자료 수치 불일치')
    kdb_vehicles = {v for label in kdb_counts for _, v in selected[label]}
    if 'PE' not in kdb_vehicles:
        raise ValueError('2021 뉴딜 수시 산업은행 주관 리그에 PE 투자기구 미확인')
    deadline = date(2021, 5, 18)
    if not notices['recruitment']['date'] < deadline.isoformat() < notices['applications']['date']:
        raise ValueError('2021 뉴딜 수시 모집·마감·접수 결과 일정 불일치')
    scope = 'PE·VC 공동 모집'
    result = notices['selection']['url']
    digest = hashlib.sha256(json.dumps(_IDENTITY, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    identifier, program_key = 'kdb-2021-' + digest[:16], 'joint:' + digest
    keys = {source_key(n['url']) for n in notices.values()}
    for old in current_programs:
        title = compact(old['title'])
        same = (old.get('joint_history_identity') == _IDENTITY or any(source_key(e['url']) in keys for e in old['events'])
                or (old['institution_id'] == 'kdb' and '뉴딜' in title and '2021' in title and '수시' in title))
        if same and (old['id'], old['institution_id'], old.get('source_program_key')) != (identifier, 'kdb', program_key):
            raise ValueError('2021 뉴딜 수시 후보가 기존 사업·원문과 겹침')
    applied_kdb = sum(counts[label] for label in kdb_counts)
    screened_kdb = sum(len(screened[label]) for label in kdb_counts)
    timeline = {
        'recruitment': '공동 모집 · 산업은행 주관 정시보완(1,200억원)·지역뉴딜·뉴딜루키',
        'applications': f'산업은행 주관 리그 {applied_kdb}개사 접수(기업투자 전체 27개사)',
        'screening': f'산업은행 주관 리그 {screened_kdb}개사 통과(기업투자 전체 19개사)',
        'selection': f"산업은행 주관 리그 {plan['count']}개사 선정(기업투자 전체 11개사)",
    }
    events = [{'date': n['date'], 'type': n['event_type'], 'title': n['title'], 'url': n['url'],
               'detail': timeline[role]} for role, n in notices.items()]
    names = [(label, name) for label in kdb_counts for name, _ in selected[label]]
    gps, gp_tracks = [], {}
    for label, name in names:
        gps.append({'name': name, 'id': 'kdb-' + hashlib.sha256(name.encode()).hexdigest()[:16],
                    'asset_scope': scope, 'source_url': result})
        gp_tracks[name] = label
    won = 10**8
    joint = plan['policy'] + plan['designated']
    segments = [{'name': label, 'manager_count': str(count), 'fund_target_range_krw': [size * won, size * won],
                 'fund_target_total_krw': target * won} for label, size, target, count in _KDB_LEAGUES]
    program = {'id': identifier, 'institution_id': 'kdb', 'institution_name': '한국산업은행',
               'title': '정책형 뉴딜펀드 2021년 수시 · 산업은행 주관 정시보완(1,200억원)·지역뉴딜·뉴딜루키',
               'asset_scope': scope, 'status': '선정 완료',
               'source_program_key': program_key, 'joint_history_identity': dict(_IDENTITY),
               'joint_history_track_keys': [label for label, *_ in _KDB_LEAGUES], 'business_year': '2021',
               'business_round': '수시', 'basic_publication': True,
               'deadline': '2021-05-18T16:00:00+09:00', 'deadline_precision': 'datetime',
               'events': events, 'selected_gps': gps, 'gp_tracks': gp_tracks,
               'manager_list_sources': {'selected_gps': result}, 'segments': segments,
               'commitment_label': f'공동출자 예정 {joint:,}억원', 'fund_target_label': f"{plan['formation']:,}억원",
               'manager_count_label': f"{plan['count']}개 팀",
               'commitment_detail': (f"정책출자 {plan['policy']:,}억원 · IBK뉴딜펀드 {plan['designated']:,}억원 "
                                     '(정시보완 1,200억원 펀드 3개 · 지역뉴딜·뉴딜루키 250억원 펀드 각 2개)'),
               'contribution_note': ('기업투자 전체 정책출자 2,430억원(정부재정·산업은행·성장사다리펀드) 중 정시보완 500억원 '
                                     '리그 620억원은 한국성장금융이 주관합니다. 산업은행 주관 리그의 출자자별·리그별 배분은 '
                                     '공고에 없습니다(공동출자비율 1,200억원 40.8%·지역뉴딜 60%·뉴딜루키 48%).'),
               'primary_investment': {'source_url': kgrowth_notice['url'], 'items': [
                   '5대 핵심산업(D.N.A., 미래차·그린모빌리티, 친환경 녹색산업, SOC·물류 디지털화, 스마트제조·스마트팜) '
                   '또는 디지털·그린뉴딜 자율제안']},
               'extraction_evidence': {'joint_recruitment': [
                   {'source_url': kgrowth_notice['url'], 'sha256': kgrowth_notice['sha256'],
                    'attachment_sha256': sha} for sha in sorted(kgrowth_notice['attachment_hashes'].values())]},
               'funding_plan': {'basis': 'joint_contributors_recruitment_plan', 'pe_annual_own_commitment_eligible': False,
                                'planned_joint_commitment_total_krw': joint * won,
                                'lead_institution_own_planned_krw': None,
                                'planned_formation_target_krw': plan['formation'] * won}}
    _refresh(program, [], checked_at)
    return program, list(notices.values())
