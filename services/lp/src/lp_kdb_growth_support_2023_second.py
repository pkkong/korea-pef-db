"""Replay the second 2023 Growth Support call, its reannouncement and result.

신한자산운용 posted six notices (139~144). The first call (9/12) named the
track 성장지원 일반 대형; the reannouncement (10/16) and the result named it
성장지원 매칭. One program is published only when both recruitment PDFs show
the same allocation, team count, target, lead manager and investment duty, and
when every intake/screening/result table names the same track size.
The reannouncement deadline is the current one; the first deadline stays only
as the first call's own event.
"""

from datetime import date, time
import hashlib
import json
import re
from urllib.parse import urljoin

try:
    from . import lp_board_adapters_banks as boards
    from . import lp_kdb_materials_history_import as materials, lp_newdeal_history_import as joint, lp_pdf_ocr
    from .collect_lp_history_attachments import read_attachment
    from .lp_history_notices import GROWTH_SECOND_2023_IMPORT_KIND as IMPORT_KIND, GROWTH_SECOND_2023_KIND as NOTICE_KIND
    from .lp_notice_publication import _refresh
    from .lp_notice_triage import compact
except ImportError:
    import lp_board_adapters_banks as boards
    import lp_kdb_materials_history_import as materials
    import lp_newdeal_history_import as joint
    import lp_pdf_ocr
    from collect_lp_history_attachments import read_attachment
    from lp_history_notices import GROWTH_SECOND_2023_IMPORT_KIND as IMPORT_KIND, GROWTH_SECOND_2023_KIND as NOTICE_KIND
    from lp_notice_publication import _refresh
    from lp_notice_triage import compact


BUNDLE_KIND = 'lp_kdb_growth_support_second_2023_source_v1'
_ORIGIN = 'https://www.shinhanfund.com'
_DETAIL = re.compile(re.escape(_ORIGIN) + r'/ko/(?:pc|mobile)/board/noticeView\?no=([1-9]\d*)')
_FILE = re.compile(re.escape(_ORIGIN) + r'/file/download/([1-9]\d*)')
_HEAD = '혁신성장펀드(성장지원펀드)2023년2차'
_IDENTITY = {'target_institution_id': 'kdb', 'fund': '혁신성장펀드', 'year': '2023', 'round': '2차', 'track': '성장지원 매칭'}
_STAGES = {
    'recruitment': ('최초 모집 공고', '위탁운용사선정계획공고'),
    'intake': ('접수 결과', '출자사업위탁운용사지원현황공고'),
    'reannouncement': ('모집 공고', '위탁운용사선정계획(재)공고'),
    'applications': ('접수 결과', '위탁운용사제안서최종접수결과'),
    'screening': ('1차 심사 결과', '위탁운용사서류심사통과운용사'),
    'selection': ('선정 결과', '위탁운용사선정결과'),
}
_CALLS = ('recruitment', 'reannouncement')
_LEAD = '신한자산운용'


def source_key(url):
    found = _DETAIL.fullmatch(url)
    return ('shinhanfund', found[1]) if found else materials.source_key(url)


def _receipt(receipt, url, checked_at):
    if (receipt.get('url') != url or receipt.get('final_url') != url or receipt.get('status') != 200
            or not joint._stamp('2023-01-01T00:00:00+00:00') <= joint._stamp(receipt['checked_at']) <= joint._stamp(checked_at)):
        raise ValueError('성장지원 2차 원응답 주소·관측시각 불일치')
    raw = joint._decode(receipt['raw_base64'], 2_000_000)
    if len(raw) != receipt['bytes'] or hashlib.sha256(raw).hexdigest() != receipt['sha256']:
        raise ValueError('성장지원 2차 원응답 크기·지문 불일치')
    return raw


def _detail(raw, url, role):
    key = _DETAIL.fullmatch(url)
    root = boards._Document(raw).root
    head = boards._one(root.nodes(cls='board-head'), '신한 공지 머리말')
    title = boards._one(head.nodes('h2', 'bv-title'), '신한 공지 제목').clean()
    stamp = boards._one(head.nodes('span', 'bv-date'), '신한 공지 게시일').clean().replace('.', '-')
    body = boards._one(root.nodes(cls='board-cont'), '신한 공지 본문').clean()
    canonical = boards._one((n.attrs.get('href') for n in root.nodes('link') if n.attrs.get('rel') == 'canonical'), '신한 공지 표준 주소')
    files, names = [], {}
    for link in root.nodes('a', 'atc-link'):
        file = urljoin(url, link.attrs['href'])
        name = boards._one(link.nodes('span', 'atc-name'), '신한 공지 첨부명').clean()
        if not _FILE.fullmatch(file) or file in names:
            raise ValueError('신한 공지 첨부 주소 형식·중복 불일치')
        files.append(file)
        names[file] = name
    links = {}
    for nav in root.nodes('dl', 'bnv-def'):
        label = boards._one(nav.nodes('dt'), '공지 인접 링크 종류').clean()
        link = boards._one(nav.nodes('a', 'bnv-link'), '공지 인접 링크').attrs['href']
        if label in links:
            raise ValueError('신한 공지 인접 링크 중복')
        links[label] = urljoin(url, link)
    if (not key or canonical != url or raw.lower().count('</html>') != 1
            or compact(title) != _HEAD + _STAGES[role][1] or not stamp.startswith('2023-')
            or date.fromisoformat(stamp).isoformat() != stamp or compact('혁신성장펀드(성장지원펀드)2023년2차') not in compact(body)
            or not files):
        raise ValueError('성장지원 2023년 2차 공지의 주소·제목·본문·첨부 불일치')
    return {'source_id': key[1], 'url': url, 'title': title, 'date': stamp, 'body': body,
            'attachments': files}, links, names


def _main_pdf(role, files, names):
    """The call's own announcement PDF, not its application forms."""
    if role in _CALLS:
        found = [f for f in files if '공고문' in compact(names[f]) and compact(names[f]).endswith('.pdf')]
    else:
        found = [f for f in files if compact(names[f]).endswith('.pdf')]
    return boards._one(iter(found), '성장지원 2차 공고 본문 PDF')


def validate_retained_notice(notice, checked_at):
    proof = notice['discovery_provenance']
    raw = proof['detail_html']
    role = proof['role']
    parsed, _, names = _detail(raw, notice['url'], role)
    hashes = notice['attachment_hashes']
    main = _main_pdf(role, parsed['attachments'], names)
    if (notice.get('history_import') != NOTICE_KIND or notice['institution_id'] != 'shinhanfund'
            or notice.get('source_channel') != 'shinhanfund_joint_history' or proof['kind'] != 'shinhanfund_joint_detail_v1'
            or notice['event_type'] != _STAGES[role][0] or any(notice[k] != v for k, v in parsed.items())
            or notice.get('attachment_bytes') or set(hashes) != set(parsed['attachments'])
            or set(notice['attachment_texts']) != {main}
            or not all(re.fullmatch(r'[a-f0-9]{64}', sha) for sha in hashes.values())
            or hashlib.sha256(raw.encode()).hexdigest() != proof['detail_sha256']
            or hashlib.sha256(notice['body'].encode()).hexdigest() != notice['sha256']
            or joint._stamp(notice['checked_at']) > joint._stamp(checked_at)):
        raise ValueError('성장지원 2023년 2차 보존 공고의 신원 또는 원문 지문 불일치')
    if role in _CALLS:
        if set(notice['attachment_ocr']) != {main}:
            raise ValueError('성장지원 2차 모집 OCR 대상 불일치')
        ocr = notice['attachment_ocr'][main]
        helper_sha = ocr['helper_sha256']
        if not re.fullmatch(r'[a-f0-9]{64}', helper_sha):
            raise ValueError('성장지원 2차 보존 OCR 실행기 지문 불일치')
        lp_pdf_ocr.validate_proof(ocr, hashes[main], ocr['input_bytes'], helper_sha)
    elif 'attachment_ocr' in notice:
        raise ValueError('성장지원 2차 결과 공고에 예상하지 않은 OCR')
    return notice


def _read(source, checked_at):
    notices, texts, links = {}, {}, {}
    helper_sha = hashlib.sha256(lp_pdf_ocr.HELPER.read_bytes()).hexdigest()
    for role, (stage, _) in _STAGES.items():
        document = source['documents'][role]
        detail = document['html']
        raw = _receipt(detail, detail['url'], checked_at).decode('utf-8')
        parsed, links[role], names = _detail(raw, detail['url'], role)
        received = {}
        for file in document['files']:
            received[file['url']] = _receipt(file, file['url'], checked_at)
            if file['referer'] != parsed['url']:
                raise ValueError('성장지원 2차 첨부의 공지 연결 불일치')
        if list(received) != parsed['attachments']:
            raise ValueError('성장지원 2차 공지 첨부 목록과 보존 파일 불일치')
        main = _main_pdf(role, parsed['attachments'], names)
        pdf = received[main]
        contents = read_attachment(pdf)
        if contents['format'] != 'pdf' or not pdf.rstrip().endswith(b'%%EOF'):
            raise ValueError('성장지원 2차 본문 PDF 형식 불일치')
        texts[role] = contents['text']
        notice = {**parsed, 'institution_id': 'shinhanfund', 'source_channel': 'shinhanfund_joint_history',
                  'history_import': NOTICE_KIND, 'event_type': stage, 'checked_at': detail['checked_at'],
                  'sha256': hashlib.sha256(parsed['body'].encode()).hexdigest(),
                  'discovery_provenance': {'kind': 'shinhanfund_joint_detail_v1', 'role': role,
                                           'detail_html': raw, 'detail_sha256': detail['sha256']},
                  'attachment_hashes': {f['url']: f['sha256'] for f in document['files']},
                  'attachment_texts': {main: texts[role]}}
        if role in _CALLS:
            proof = source['recruitment_ocr'][role]
            if proof.get('helper_sha256') != helper_sha:
                raise ValueError('성장지원 2차 모집 OCR 실행기 지문 불일치')
            notice['attachment_ocr'] = {main: lp_pdf_ocr.validate_result(proof, pdf, helper_sha)}
        notices[role] = validate_retained_notice(notice, checked_at)
    pairs = zip(_STAGES, tuple(_STAGES)[1:])
    if any(links[left].get('다음 글') != notices[right]['url'] or links[right].get('이전 글') != notices[left]['url']
           or notices[left]['date'] >= notices[right]['date'] for left, right in pairs):
        raise ValueError('성장지원 2차 여섯 공지의 날짜 또는 인접 링크 불일치')
    return notices, texts


def _call_terms(role, text, pages):
    """Read one call's allocation, track label, deadline and duty from its own PDF."""
    first, second, third = (compact(page['text']) for page in pages[:3])
    # pypdf versions differ only in the spaces around glued table cells:
    # '성장지원\n일반 대형 700 … 5,000 신한' or '성장지원일반대형 700 … 5,000신한자산'.
    label = {'recruitment': r'일반\s*대형', 'reannouncement': r'매칭'}[role]
    row = boards._one(re.finditer(r'성장지원\s*' + label + r'\s*([\d,]+)\s+([\d,]+)\s+(\d+\.\d)%\s+([\d,]+)\s+(\d+)\s+([\d,]+)\s*신한',
                                  text), '성장지원 2차 분야별 출자표')
    government, own, per_fund, count, target = (int(row[i].replace(',', '')) for i in (1, 2, 4, 5, 6))
    ratio = row[3]
    total = government + own
    numbers = f'{government}{own}{ratio}%{per_fund:,}{count}{target:,}'
    # The OCR reads the merged 지원 분야 cell around the numbers; the visual
    # label differs only in the track name, never in amounts.
    visual = {'recruitment': '대형' + numbers + '일반자산', 'reannouncement': numbers + '매칭자산'}[role]
    if (total * 1000 != target * int(ratio.replace('.', '')) or target != count * per_fund
            or not re.search(rf'정부재정\s*재정모펀드\s*\(\s*\)\s*한국산업은행\s*{government}\s+{own}\s+{total}\s', text)
            or f'정책출자자위탁운용금액:총{total:,}억원이내' not in first
            or f'정부재정(재정모펀드)한국산업은행합계금액{government}{own}{total}' not in first
            or visual not in first or '출자계획(기업투자블라인드펀드)' not in first
            or '성장지원펀드와혁신산업펀드간중복지원은허용하지않음' not in first
            or '공동운용(co-gp)제안은허용하지않음' not in second
            or not all(x in second for x in ('기관전용사모집합투자기구', '경영참여목적에한함', '신기술사업투자조합', '벤처투자조합'))
            or not all(x in compact(text) for x in ('기관전용사모집합투자기구', '벤처투자조합'))
            or not third.startswith('나.주요출자조건') or '성장지원매칭' not in third):
        raise ValueError('성장지원 2차 출자표·주관·PE/VC 범위의 교차 확인 실패')
    due = boards._one(re.finditer(r'접수일시(?:[0○•])?2023년(\d+)월(\d+)일\(([월화수목금토일])\)(\d{2}:\d{2})~(\d{2}:\d{2})',
                                  first), '성장지원 2차 원문 마감')
    day = date(2023, int(due[1]), int(due[2]))
    if '월화수목금토일'[day.weekday()] != due[3] or time.fromisoformat(due[4]) >= time.fromisoformat(due[5]):
        raise ValueError('성장지원 2차 모집 마감의 요일·시각 불일치')
    duty = boards._one(re.finditer(r'정책출자금액의(\d+)배이상을창업후(\d+)년이상경과하고투자전기업(?:투자비율)?가치가([\d,]+)억원'
                                   r'이상인중소[·•ㆍ]중견기업에투자', third), '성장지원 매칭 투자 의무')
    multiple, tenure, pre_money = (int(value.replace(',', '')) for value in duty.groups())
    if not (multiple > 0 and tenure > 0 and pre_money > 0):
        raise ValueError('성장지원 매칭의 기업 요건과 투자배수 불일치')
    return {'government': government, 'own': own, 'ratio': ratio, 'per_fund': per_fund, 'count': count,
            'target': target, 'duty': (multiple, tenure, pre_money)}, (day, due[5])


def _names(lines):
    names = [re.sub(r'\s+', '', line) for line in lines]
    if any(not re.fullmatch(r'[가-힣A-Za-z]{2,35}', name) for name in names) or len(set(names)) != len(names):
        raise ValueError('성장지원 2차 운용사 이름 형식·중복 불일치')
    return names


def _table(text, label, terms, applicants):
    """Rows after the size cell of a one-track Shinhan result table."""
    head = rf'성장지원{label}\({terms["count"]}\){terms["per_fund"]:,}(?:\(총|총\(){terms["target"]:,}\)'
    if applicants is not None:
        head += str(applicants)
    if not re.search(head, compact(text)):
        raise ValueError('성장지원 2차 결과표의 분야·규모 불일치')
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    size = boards._one((i for i, line in enumerate(lines) if f'{terms["target"]:,}' in line), '성장지원 2차 결과표 규모 칸')
    rows = lines[size + 1:]
    if applicants is not None and rows and rows[0] == str(applicants):
        rows = rows[1:]
    return rows


def _rosters(texts, terms):
    # pypdf's text order turns the visual 'IMM 프라이빗에쿼티' of two tables into
    # '프라이빗에쿼티IMM'. Expand only that exact pair when the other same-track
    # tables of this call independently show the Latin-first name.
    final = _names(_table(texts['applications'], '일반/대형', terms, 3))
    screened = _names(_table(texts['screening'], '일반/대형', terms, 3))
    swap = {'프라이빗에쿼티IMM': 'IMM프라이빗에쿼티'} if 'IMM프라이빗에쿼티' in final and 'IMM프라이빗에쿼티' in screened else {}
    first = [swap.get(name, name) for name in _names(_table(texts['intake'], '일반대형/', terms, 3))]
    result = _table(texts['selection'], '매칭', terms, None)
    if result.count(_LEAD) != 1:
        raise ValueError('성장지원 2차 선정 결과의 주관기관 불일치')
    selected = [swap.get(name, name) for name in _names([row for row in result if row != _LEAD])]
    if (len(final) != 3 or first != final or screened != final or len(selected) != terms['count']
            or [name for name in final if name in selected] != selected):
        raise ValueError('성장지원 2차 접수·서류심사·선정의 운용사 불일치')
    return final, screened, selected


def project(source, current_programs, checked_at):
    if (not isinstance(source, dict) or set(source) != {'kind', 'institution_id', 'documents', 'recruitment_ocr'}
            or source['kind'] != BUNDLE_KIND or source['institution_id'] != 'kdb' or set(source['documents']) != set(_STAGES)
            or set(source['recruitment_ocr']) != set(_CALLS)):
        raise ValueError('성장지원 2차 가져오기 원문 형식 불일치')
    notices, texts = _read(source, checked_at)
    calls = {}
    for role in _CALLS:
        pdf, = notices[role]['attachment_ocr']
        calls[role] = _call_terms(role, texts[role], notices[role]['attachment_ocr'][pdf]['pages'])
    (terms, (first_day, first_end)), (re_terms, (due, end)) = calls['recruitment'], calls['reannouncement']
    if terms != re_terms:
        raise ValueError('최초 공고와 재공고의 출자 조건이 달라 같은 사업으로 볼 수 없음')
    if not (first_day.isoformat() == notices['intake']['date'] < notices['reannouncement']['date']
            < due.isoformat() == notices['applications']['date']):
        raise ValueError('성장지원 2차 최초 마감·재공고 마감과 접수 공지 날짜 불일치')
    applied, screened, names = _rosters(texts, terms)
    government, own, per_fund, count, target = (terms[k] for k in ('government', 'own', 'per_fund', 'count', 'target'))
    multiple, tenure, pre_money = terms['duty']
    scope = 'PE·VC 공동 모집'
    result = notices['selection']['url']
    digest = hashlib.sha256(json.dumps(_IDENTITY, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    identifier, program_key = 'kdb-2023-' + digest[:16], 'joint:' + digest
    keys = {source_key(n['url']) for n in notices.values()}
    for old in current_programs:
        title = compact(old['title'])
        same = (old.get('joint_history_identity') == _IDENTITY or any(source_key(e['url']) in keys for e in old['events'])
                or (old['institution_id'] == 'kdb' and '성장지원' in title and '2023년2차' in title))
        if same and (old['id'], old['institution_id'], old.get('source_program_key')) != (identifier, 'kdb', program_key):
            raise ValueError('성장지원 2차 후보가 기존 사업·원문과 겹침')
    timeline = {'recruitment': f'최초 공고 · 성장지원 일반 대형 · {first_day.month}월 {first_day.day}일 {first_end} 마감',
                'intake': f'최초 공고 기준 {len(applied)}팀 지원',
                'reannouncement': f'재공고 · {_LEAD} 주관 성장지원 매칭',
                'applications': f'재공고 최종 {len(applied)}팀 접수',
                'screening': f'{len(screened)}팀 통과', 'selection': f'{count}팀 선정'}
    events = [{'date': n['date'], 'type': n['event_type'], 'title': n['title'], 'url': n['url'],
               'detail': timeline[role]} for role, n in notices.items()]
    gps = [{'name': name, 'id': 'kdb-' + hashlib.sha256(name.encode()).hexdigest()[:16], 'asset_scope': scope, 'source_url': result}
           for name in names]
    won = 10**8
    program = {'id': identifier, 'institution_id': 'kdb', 'institution_name': '한국산업은행',
               'title': '혁신성장펀드 2023년 2차 · 성장지원 매칭', 'asset_scope': scope, 'status': '선정 완료',
               'source_program_key': program_key, 'joint_history_identity': dict(_IDENTITY),
               'joint_history_track_keys': ['성장지원 매칭'], 'business_year': '2023', 'business_round': '2차',
               'basic_publication': True, 'deadline': f'{due.isoformat()}T{end}:00+09:00', 'deadline_precision': 'datetime',
               'deadline_source_url': notices['reannouncement']['url'],
               'events': events, 'selected_gps': gps, 'gp_tracks': {g['name']: '매칭' for g in gps},
               'manager_list_sources': {'selected_gps': result},
               'commitment_label': f'공동 정책출자 예정 {own+government:,}억원 이내', 'fund_target_label': f'{target:,}억원',
               'manager_count_label': f'{count}팀',
               'commitment_detail': f'산업은행 {own:,}억원 · 정부 재정 {government:,}억원 · 펀드별 결성 목표 {per_fund:,}억원',
               'contribution_note': f'{_LEAD} 주관 성장지원 매칭',
               'funding_plan': {'basis': 'joint_contributors_recruitment_plan', 'pe_annual_own_commitment_eligible': False,
                                'planned_joint_commitment_total_krw': (own+government) * won,
                                'lead_institution_own_planned_krw': own * won, 'planned_formation_target_krw': target * won},
               'primary_investment': {'source_url': notices['reannouncement']['url'], 'items': [
                   f'정책출자금액의 {multiple}배 이상을 창업 후 {tenure}년 이상 지나고 투자 전 기업가치 {pre_money:,}억원 이상인 '
                   '중소·중견기업에 투자']}}
    _refresh(program, [], checked_at)
    return program, list(notices.values())
