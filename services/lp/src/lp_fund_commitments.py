"""Formed funds and actual LP commitments for selected managers (E-3 step 3).

A selection is not a commitment. After an LP selects a manager, the fund may
close later, under a different name, split into several vehicles, or the LP
may withdraw. So nothing here is inferred: each fact is a reviewed record in
``data/lp_fund_commitments.json`` that cites an official public original.

Stages are kept apart and each needs its own source:

* ``formed``    the fund this program's selection went into closed
                (fund name; ``amount_krw`` is the fund's total size if stated)
* ``committed`` this LP's commitment to that fund (``amount_krw`` = the LP's
                own commitment, empty when the source does not state it)
* ``paid_in``   capital this LP has paid in, as of ``as_of``
* ``withdrawn`` this LP's commitment to the selected manager was cancelled

The recruitment budget (모집 예정액) and per-manager planned amount (선정 출자
예정) stay where they are on the program page; they are not commitments.

``fund_name_is_legal`` is true only when the cited source states the fund's
legal name; otherwise ``fund_name`` describes the fund (for example its
league) and the flag stays false, which is the default.

Allowed sources are official only: the LP itself, the manager itself, the
FSS disclosure (formation facts only: it never names LPs) or a government
release. Press reports are not accepted here. A record whose program or
manager is not on a published official selection roster is held, never shown,
and an invalid file never blocks the LP publication.
"""
from __future__ import annotations

import json
import re
from datetime import date
from html import escape
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[3] / 'data' / 'lp_fund_commitments.json'
SCHEMA = 'lp-fund-commitments-v1'
STAGES = ('formed', 'committed', 'paid_in', 'withdrawn')
STAGE_LABELS = {'formed': '결성', 'committed': '약정', 'paid_in': '납입', 'withdrawn': '출자 철회'}
SOURCE_KINDS = {
    'lp_official': 'LP 공식',
    'gp_official': '운용사 공식',
    'fss_disclosure': '금감원 공시',
    'government': '정부 발표',
}


def _valid_date(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _name_key(value):
    return re.sub(r'\s+|\(주\)|㈜|주식회사', '', str(value or ''))


def validate_record(record):
    """Return a cleaned record or raise ValueError."""
    if not isinstance(record, dict) or not re.fullmatch(r'[a-z0-9_-]+', str(record.get('program_id', ''))):
        raise ValueError('record needs a program ID')
    stage = record.get('stage')
    if stage not in STAGES:
        raise ValueError('unknown stage')
    gp_name = ' '.join(str(record.get('gp_name') or '').split())
    if not gp_name:
        raise ValueError('record needs the selected manager name')
    fund_name = ' '.join(str(record.get('fund_name') or '').split())
    if stage in ('formed', 'committed', 'paid_in') and not fund_name:
        raise ValueError(f'{stage} needs the fund name')
    fss_fund_id = str(record.get('fss_fund_id') or '').strip()
    if fss_fund_id and not re.fullmatch(r'[0-9]+', fss_fund_id):
        raise ValueError('FSS fund ID must be the fund_master ID')
    amount = record.get('amount_krw')
    if stage == 'withdrawn' and amount is not None:
        raise ValueError('a withdrawal has no amount')
    if amount is not None and (isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0):
        raise ValueError('amount_krw is a positive integer or null (not stated)')
    if not _valid_date(record.get('as_of')):
        raise ValueError('record needs the as-of date of the source')
    source = record.get('source')
    if (not isinstance(source, dict) or source.get('kind') not in SOURCE_KINDS
            or not str(source.get('url', '')).startswith('https://')
            or not str(source.get('publisher', '')).strip() or not str(source.get('title', '')).strip()
            or not _valid_date(source.get('date'))):
        raise ValueError('source needs an official kind, publisher, title, date and https URL')
    if source['kind'] == 'fss_disclosure' and stage != 'formed':
        raise ValueError('the FSS disclosure does not name LPs: formation facts only')
    legal = record.get('fund_name_is_legal', False)
    if not isinstance(legal, bool):
        raise ValueError('fund_name_is_legal is true or false')
    if legal and not fund_name:
        raise ValueError('a legal fund name needs the fund name')
    cleaned = {'program_id': record['program_id'], 'gp_name': gp_name, 'stage': stage,
               'fund_name': fund_name, 'fund_name_is_legal': legal, 'fss_fund_id': fss_fund_id, 'amount_krw': amount,
               'as_of': record['as_of'],
               'source': {k: str(source[k]).strip() for k in ('kind', 'publisher', 'title', 'url', 'date')}}
    if str(record.get('note') or '').strip():
        cleaned['note'] = str(record['note']).strip()
    return cleaned


def load_fund_commitments(programs, path=DEFAULT_PATH):
    """Map program ID -> reviewed records, and the held entries with reasons.

    A record is held when its program is not published or its manager is not
    on that program's official selected roster.
    """
    try:
        raw = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}, []
    except (OSError, ValueError) as error:
        return {}, [{'program_id': '', 'reason': f'unreadable file: {error}'}]
    if not isinstance(raw, dict) or raw.get('schema') != SCHEMA or not isinstance(raw.get('records'), list):
        return {}, [{'program_id': '', 'reason': 'unknown schema'}]
    known = {p['id']: p for p in programs}
    out, holds, seen = {}, [], set()
    for entry in raw['records']:
        try:
            record = validate_record(entry)
        except ValueError as error:
            holds.append({'program_id': str(entry.get('program_id', '')) if isinstance(entry, dict) else '',
                          'reason': str(error)})
            continue
        program = known.get(record['program_id'])
        roster = {_name_key(g['name']): g['name'] for g in (program or {}).get('selected_gps') or []}
        key = (record['program_id'], _name_key(record['gp_name']), record['stage'], record['fund_name'])
        if program is None:
            holds.append({'program_id': record['program_id'], 'reason': 'program not published'})
        elif _name_key(record['gp_name']) not in roster:
            holds.append({'program_id': record['program_id'], 'reason': 'manager not on the official selected roster'})
        elif key in seen:
            holds.append({'program_id': record['program_id'], 'reason': 'duplicate entry'})
        else:
            seen.add(key)
            record['gp_name'] = roster[_name_key(record['gp_name'])]
            out.setdefault(record['program_id'], []).append(record)
    return out, holds


def amount_label(amount_krw):
    if not amount_krw:
        return ''
    value = amount_krw / 100_000_000
    return f'{value:,.0f}억원' if value >= 1 else f'{amount_krw:,}원'


def _source_link(record):
    s = record['source']
    return (f'<a class="source-link" href="{escape(s["url"], quote=True)}" target="_blank" rel="noreferrer" '
            f'title="{escape(s["publisher"] + " · " + s["title"], quote=True)}">{escape(SOURCE_KINDS[s["kind"]])} 원문</a>')


def _cell(records, stage, amount_caption):
    rows = [r for r in records if r['stage'] == stage]
    if not rows:
        return '<span class="muted">확인 전</span>'
    parts = []
    for r in rows:
        bits = []
        if stage == 'formed':
            bits.append(f'<strong>{escape(r["fund_name"])}</strong>')
        elif stage != 'withdrawn':
            bits.append(f'<strong>{escape(amount_label(r["amount_krw"]) or "금액 미공개")}</strong>')
            bits.append(f'<small>{escape(r["fund_name"])}</small>')
        else:
            bits.append('<strong>출자 철회</strong>')
        if stage == 'formed' and r['amount_krw']:
            bits.append(f'<small>{amount_caption} {escape(amount_label(r["amount_krw"]))}</small>')
        bits.append(f'<small>{escape(r["as_of"].replace("-", "."))} 기준 · {_source_link(r)}</small>')
        if r.get('note'):
            bits.append(f'<small>{escape(r["note"])}</small>')
        parts.append('<div>' + ''.join(bits) + '</div>')
    return ''.join(parts)


def formation_section_html(program, records):
    """결성·약정 table for a program with at least one reviewed record."""
    if not records:
        return ''
    by_gp = {}
    for r in records:
        by_gp.setdefault(r['gp_name'], []).append(r)
    rows = ''
    for gp in program.get('selected_gps') or []:
        mine = by_gp.get(gp['name'], [])
        commit_cell = (_cell(mine, 'withdrawn', '') if any(r['stage'] == 'withdrawn' for r in mine)
                       else _cell(mine, 'committed', ''))
        rows += (f'<tr><td class="league-name">{escape(gp["name"])}</td>'
                 f'<td data-label="결성 펀드">{_cell(mine, "formed", "결성 총액")}</td>'
                 f'<td data-label="LP 약정">{commit_cell}</td>'
                 f'<td data-label="납입">{_cell(mine, "paid_in", "")}</td></tr>')
    return ('<section id="formation"><h2>결성·약정</h2>'
            '<div class="scroll"><table class="league-table formation-table"><thead><tr><th>운용사</th><th>결성 펀드</th>'
            '<th>LP 약정</th><th>납입</th></tr></thead><tbody>' + rows + '</tbody></table></div>'
            '<p class="muted">선정은 약정이 아닙니다. 결성·약정·납입은 각각 공식 원문으로 확인된 것만 적고, '
            '원문에 없는 금액은 비워 둡니다. 모집 예정액과 선정 출자 예정액은 위 표 기준입니다.</p></section>')


def institution_row_html(program, records, selected_count):
    """Short line for a program row on the institution page: 결성 확인 n / 선정 m곳.

    Shown only when at least one selected manager has an officially sourced
    formed fund. Nothing is shown for 0: no record means not yet checked, not
    that the fund failed to form, and the program page already says 확인 전.
    """
    roster = {_name_key(g['name']) for g in program.get('selected_gps') or []}
    formed = {_name_key(r['gp_name']) for r in records or [] if r['stage'] == 'formed'} & roster
    if not formed or not selected_count:
        return ''
    return (f'<a class="history-formation" href="program-{escape(program["id"], quote=True)}.html#formation">'
            f'결성 확인 {len(formed)} / 선정 {selected_count}곳</a>')


def context_rows(programs, records_by_program, lp_url):
    """LP -> GP contract rows: confirmed facts for FSS-identified funds."""
    rows = []
    for p in programs:
        for r in records_by_program.get(p['id'], []):
            rows.append({
                'lpCode': p['institution_id'], 'lpName': p['institution_name'], 'programId': p['id'],
                'programName': p.get('list_title') or p.get('public_title') or p['title'],
                'programUrl': f'{lp_url}/program-{p["id"]}.html', 'gpName': r['gp_name'],
                'stage': r['stage'], 'fundName': r['fund_name'], 'fssFundId': r['fss_fund_id'],
                'amountKrw': r['amount_krw'], 'asOf': r['as_of'], 'sourceUrl': r['source']['url'],
                # Additive (still lp-public-notice-context-v1): the source class from
                # SOURCE_KINDS, and whether fundName is the fund's legal name (false:
                # the source gives none, so fundName is a description such as the league).
                'sourceKind': r['source']['kind'], 'fundNameIsLegal': r['fund_name_is_legal'],
            })
    rows.sort(key=lambda row: (row['programId'], row['gpName'], STAGES.index(row['stage']), row['fundName']))
    return rows
