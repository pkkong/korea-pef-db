"""Evidence-backed LP program pages, shared by preview and future public builds."""
from __future__ import annotations
import argparse
import json
import os
import re
import sys
from pathlib import Path
from html import escape
from collections import defaultdict
from datetime import date, timedelta

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services.shared.web.identity_marks import mark_css, mark_tone  # noqa: E402  (shared with GP)
try:
    from . import lp_brief_links as brief_links
    from . import lp_fund_commitments as fund_commitments
except ImportError:
    import lp_brief_links as brief_links
    import lp_fund_commitments as fund_commitments

GP_PUBLIC_URL = os.environ.get('GP_PUBLIC_URL', 'https://kpef-gp.vercel.app').rstrip('/')
GP_ALIAS_RULES = ROOT / 'data' / 'gp_alias_merge_rules.csv'
_LEGAL_FORMS = re.compile(r'\(주\)|㈜|주식회사|유한책임회사|유한회사')


def _raw_gp_key(name):
    key = _LEGAL_FORMS.sub('', str(name or ''))
    key = re.sub(r'[\s·.,]+', '', key)
    # Spelling variants of the same romanised words.
    key = key.replace('에퀴티', '에쿼티').replace('매니져스', '매니저스')
    return key.lower()


def _load_gp_alias_rules(path=GP_ALIAS_RULES):
    import csv
    rules = {}
    try:
        with open(path, encoding='utf-8') as handle:
            for row in csv.DictReader(handle):
                if row.get('verification_decision') == 'MERGE_ALIAS':
                    rules[_raw_gp_key(row['alias_gp_name'])] = _raw_gp_key(row['canonical_gp_name'])
    except OSError:
        pass
    return rules


_GP_ALIASES = _load_gp_alias_rules()


def gp_name_key(name):
    """Comparison key for one manager across LPs: legal forms, spaces and known
    spelling variants removed, reviewed GP aliases (gp_alias_merge_rules.csv) applied."""
    key = _raw_gp_key(name)
    return _GP_ALIASES.get(key, key)


def gp_profile_index(profiles):
    """Map published GP profile IDs and unambiguous name keys to GP service URLs.

    `profiles` is the GP public contract read at publish time: {profile_id: name}
    for the published snapshot's gp-<id>.html pages. Missing contract -> no links."""
    by_id, by_name, clashes = {}, {}, set()
    for pid, name in (profiles or {}).items():
        if not re.fullmatch(r'[0-9]+', str(pid)) or not str(name or '').strip():
            continue
        url = f'{GP_PUBLIC_URL}/gp-{pid}.html'
        by_id[str(pid)] = url
        key = gp_name_key(name)
        if key in by_name and by_name[key] != url:
            clashes.add(key)
        by_name[key] = url
    for key in clashes:
        by_name.pop(key, None)
    return by_id, by_name


def gp_profile_url(gp, index):
    by_id, by_name = index
    if isinstance(gp, dict):
        if gp.get('master_id') and str(gp['master_id']) in by_id:
            return by_id[str(gp['master_id'])]
        name = gp.get('name')
    else:
        name = gp
    return by_name.get(gp_name_key(name))


def validate(data):
    date.fromisoformat(data['as_of'])
    ids = set()
    for p in data['programs']:
        if not re.fullmatch(r'[a-z0-9_-]+', p['id']) or p['id'] in ids:
            raise ValueError('Invalid or duplicate program ID')
        ids.add(p['id'])
        if not p['events'] or any(not e['url'].startswith('https://') for e in p['events']):
            raise ValueError('Every program/event requires a source')
        if p['status'] == '선정 완료' and not p['selected_gps']:
            raise ValueError('Completed selection requires sourced GP results')
        for gp in p['selected_gps']:
            if not gp.get('source_url') or not gp.get('asset_scope'):
                raise ValueError('GP selections require source and asset scope')
            if gp['source_url'] not in {e['url'] for e in p['events'] if e['type'] in ('최종 선정', '선정 결과')}:
                raise ValueError('Selected GP must link to this program final result event')
        if p.get('preferred_gps'):
            names = p['preferred_gps']
            origin = p.get('manager_list_sources', {}).get('preferred_gps')
            if (not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names)
                    or len(names) != len(set(names)) or origin not in {
                        e['url'] for e in p['events'] if e['type'] == '우선협상대상자'}):
                raise ValueError('Preferred bidders require a distinct sourced preferred stage')
        for e in p['events']:
            date.fromisoformat(e['date'])
            if e['date'] > data['as_of']:
                raise ValueError('Future event cannot be a completed timeline event')
    return data

def h(value):
    return escape(str(value or ''), quote=True)


def assert_selected_gp_history(before, after):
    """Preserve existing GP facts; separately validated additions may be appended.

    This guard does not approve sources. Callers must replay source evidence
    and validate complete projected programs before using it.
    """
    current = {p['id']: p for p in after}
    for previous in before:
        if previous['id'] not in current:
            raise ValueError('Existing program missing')
        selections = current[previous['id']].get('selected_gps', [])
        for gp in previous.get('selected_gps', []):
            if not any(all(candidate.get(key) == value for key, value in gp.items()) for candidate in selections):
                raise ValueError('Existing selected GP evidence changed or disappeared')
        if previous.get('preferred_gps'):
            updated = current[previous['id']]
            if (not set(previous['preferred_gps']) <= set(updated.get('preferred_gps', []))
                    or previous.get('manager_list_sources', {}).get('preferred_gps') !=
                    updated.get('manager_list_sources', {}).get('preferred_gps')):
                raise ValueError('Existing preferred bidder evidence changed or disappeared')

def source(url, label='공식 원문'):
    if not url.startswith('https://'):
        return h(label)
    return f'<a href="{h(url)}" target="_blank" rel="noopener">{h(label)} ↗</a>'


def _recruitment_notice(program):
    """The first sourced recruitment posting, never a result or a title year."""
    notices = [e for e in program['events'] if e['type'] == '모집 공고']
    return min(notices, key=lambda e: (e['date'], e['url'])) if notices else None


def _history_amount(program):
    """Keep the notice's amount basis; do not add budgets or infer allocations."""
    label = program.get('commitment_label') or program.get('list_commitment_label')
    if label and not re.search(r'미확인|미정', label):
        return label
    if label:
        # A stated combined budget with an unknown PE share is not a PE amount.
        return ''
    if program.get('mixed_scope'):
        # Mixed legal scope cannot tell whether a bare number is PE-only or
        # jointly budgeted. Only the source's explicit amount label is shown.
        return ''
    amount = program.get('commitment_amount_krw')
    if isinstance(amount, (int, float)) and not isinstance(amount, bool) and 0 < amount < float('inf'):
        return f'{amount / 100_000_000:,.0f}억원'
    per_fund = program.get('per_fund_amount_krw')
    if isinstance(per_fund, (int, float)) and not isinstance(per_fund, bool) and 0 < per_fund < float('inf'):
        return f'펀드당 {per_fund / 100_000_000:,.0f}억원' + (
            f' {program["per_fund_qualifier"]}' if program.get('per_fund_qualifier') else '')
    return ''

def _krw(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < float('inf')


def _own_share(allocations, own_names):
    """The institution's own entry in a sourced contributor table, or None."""
    if not isinstance(allocations, dict) or not allocations or not all(_krw(v) for v in allocations.values()):
        return None
    keys = [k for k in allocations if any(
        n and len(n) >= 3 and (n in str(k) or str(k) in n) for n in own_names if isinstance(n, str))]
    return keys[0] if len(keys) == 1 else None


def year_funding_summary(programs, own_names):
    totals, counted, excluded = year_funding_totals(programs, own_names)
    return _year_funding_html(totals, counted, excluded)


def year_funding_totals(programs, own_names):
    """One year's planned PE commitments from recruitment notices, by funding basis.

    Only amounts the notice states for a PE-only program are added. A joint
    contributor plan is split into the institution's own and the other
    contributors' share only where the source table names both; otherwise the
    amount stays in its own bucket. PE·VC joint recruitment, reannouncements
    (which may re-offer part of an earlier amount) and missing or unconfirmed
    amounts are counted but never added. These are planned amounts in notices,
    not actual commitments.
    """
    totals = {'own': 0, 'joint': 0, 'unsplit': 0}
    counted, excluded = 0, {'mixed': 0, 'credit': 0, 'credit_league': 0, 'reopen': 0, 'missing': 0}
    for p in programs:
        if p.get('mixed_scope'):
            excluded['mixed'] += 1
            continue
        if p.get('credit_scope') or str(p.get('asset_scope') or '') == '크레딧':
            # Credit leagues are public but never added to equity PE totals.
            excluded['credit'] += 1
            continue
        if re.search(r'재\s*공고|\(재\)\s*공고|재\s*모집', str(p.get('title') or '')):
            excluded['reopen'] += 1
            continue
        label = str(p.get('commitment_label') or p.get('list_commitment_label') or '')
        plan = p.get('funding_plan') if isinstance(p.get('funding_plan'), dict) else {}
        total = plan.get('planned_joint_commitment_total_krw')
        if plan.get('basis') == 'joint_contributors_recruitment_plan' and _krw(total):
            own = plan.get('lead_institution_own_planned_krw')
            if _krw(own) and own <= total:
                totals['own'] += own
                totals['joint'] += total - own
            else:
                totals['unsplit'] += total
            counted += 1
            continue
        amount = p.get('commitment_amount_krw')
        if not _krw(amount) or re.search(r'미확인|미정', label):
            excluded['missing'] += 1
            continue
        segments = [s for s in p.get('segments') or [] if isinstance(s, dict)]
        credit = sum(s['amount_krw'] for s in segments if str(s.get('name') or '') == '크레딧' and _krw(s.get('amount_krw')))
        if credit and all(_krw(s.get('amount_krw')) for s in segments) and sum(s['amount_krw'] for s in segments) == amount:
            # A credit league inside a PE programme (중기중앙회 2024) is shown on the
            # programme but kept out of the equity PE total, like credit programmes.
            totals['unsplit'] += amount - credit
            excluded['credit_league'] += 1
            counted += 1
            continue
        allocations = p.get('contribution_allocations')
        key = _own_share(allocations, own_names)
        if key and sum(allocations.values()) == amount:
            totals['own'] += allocations[key]
            totals['joint'] += amount - allocations[key]
        else:
            totals['unsplit'] += amount
        counted += 1
    return totals, counted, excluded


def _year_funding_html(totals, counted, excluded):
    if not counted:
        return ''
    eok = lambda v: f'{v / 100_000_000:,.0f}억원'
    parts = [(totals['own'], '기관 자체'), (totals['joint'], '공동 출자자'), (totals['unsplit'], '출자자 구분 미표시')]
    split = ' · '.join(f'{name} {eok(v)}' for v, name in parts if v)
    skipped = ' · '.join(f'{name} {excluded[k]}건' for k, name in (
        ('mixed', 'PE·VC 공동 모집'), ('credit', '크레딧'), ('credit_league', '크레딧 리그'), ('reopen', '재공고'),
        ('missing', '금액 미표시')) if excluded[k])
    # A single unsplit bucket repeats the total, so only the count is shown.
    only_unsplit = not totals['own'] and not totals['joint']
    html = (f'<p class="history-total"><strong>공고 기준 PE 출자 예정 {eok(sum(totals.values()))}</strong>'
            f' <span>({counted}건' + ('' if only_unsplit else f' · {split}') + ')</span>')
    if skipped:
        html += f'<span class="history-total-note">합계 제외: {h(skipped)}</span>'
    return html + '<span class="history-total-note">모집 공고의 예정액이며 실제 약정액이 아닙니다</span></p>'


CSS = '''*{box-sizing:border-box}body{margin:0;background:#fff;color:#171717;font:15px/1.65 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo",sans-serif}main{max-width:1000px;margin:auto;padding:32px 24px 110px}a{color:inherit;text-underline-offset:4px}header{border-bottom:1px solid #e8e8e8;padding-bottom:22px;margin-bottom:24px}h1{word-break:keep-all;overflow-wrap:break-word;font-size:28px;line-height:1.35;letter-spacing:-1px;margin:12px 0}h2{font-size:19px;margin:32px 0 12px}p{margin:8px 0}.muted,small{color:#737373}small{display:block}.eyebrow{font-size:12px;letter-spacing:1px;color:#666}.controls{display:flex;gap:8px;flex-wrap:wrap;margin:22px 0}input,select{font:inherit;border:1px solid #ddd;border-radius:6px;padding:10px;background:white}input{flex:1;min-width:180px}.program{padding:22px 0;border-bottom:1px solid #e8e8e8}.program h2{font-size:18px;margin:8px 0}.program a{text-decoration:none}.program a:hover{text-decoration:underline}.badge{font-size:12px;background:#f3f5f6;border-radius:4px;padding:4px 8px;color:#414b54}.facts{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;padding:20px 0;border-block:1px solid #eee}.facts strong{display:block}.timeline{padding-left:20px}.timeline li{padding:0 0 22px 12px}.timeline time{font-size:13px;color:#737373}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:15px 10px;border-bottom:1px solid #eee;vertical-align:top}th{font-size:12px;color:#737373}.scroll{overflow:auto}nav:where(.bottom-nav){position:fixed;bottom:0;left:0;right:0;background:#fffffff5;border-top:1px solid #eee;display:flex;justify-content:center;gap:80px;padding:16px;backdrop-filter:blur(10px)}nav:where(.bottom-nav) a{text-decoration:none;color:#777}nav:where(.bottom-nav) .active{color:#171717;font-weight:700}.notice{font-size:13px;color:#737373;background:#f8f8f8;padding:14px 16px;margin:24px 0}[hidden]{display:none!important}@media(max-width:600px){main{padding:22px 18px 90px}h1{font-size:23px}.facts{grid-template-columns:1fr 1fr}nav:where(.bottom-nav){gap:65px}td{min-width:105px}}'''

CSS += """.investment-purpose{padding:16px 0;border-bottom:1px solid #e3e8ee}.investment-purpose>strong{font-size:14px;color:#66717e}.investment-purpose p{margin:6px 0;font-size:16px}.investment-purpose>a{font-size:13px;color:#456181}.back{font-size:14px;color:#6d7783;text-decoration:none}.detail-header{margin-top:22px;padding-bottom:22px}.institution{font-size:15px;color:#456181}.detail-meta{display:flex;align-items:center;justify-content:space-between;gap:16px}.detail-meta>a{font-size:14px;color:#365d87}.detail-header h1{margin:12px 0 20px}.event-list{list-style:none;padding:0;margin:0;border-top:2px solid #344c68}.event{display:grid;grid-template-columns:160px minmax(0,1fr) 55px;gap:18px;padding:14px 0;border-bottom:1px solid #e3e8ee;align-items:start}.event time{font-size:14px;color:#53677f;font-variant-numeric:tabular-nums}.event strong{font-size:16px;font-weight:600}.event>a{font-size:13px;color:#4b6786}.event small{font-size:13px;margin-top:4px}.planned{background:#f8f9fb}.planned-label{font-size:12px;color:#687d94;border:1px solid #dce3ec;border-radius:3px;padding:2px 5px;margin-left:6px}#offering .facts{grid-template-columns:1fr 2fr;border-top:1px solid #e3e8ee}section{margin-bottom:30px}#schedule h2{margin-top:0}#selection{margin-bottom:0}@media(max-width:600px){.event{grid-template-columns:minmax(0,1fr) 48px;gap:5px 10px;padding:14px 0}.event time{grid-column:1;grid-row:1}.event>div{grid-column:1/-1;grid-row:2}.event>a{grid-column:2;grid-row:1}.event time{font-size:13px}.event strong{font-size:15px}.detail-meta{align-items:start}.facts strong{font-size:15px}}"""

CSS += """.stage-flow{display:flex;list-style:none;padding:12px 0;gap:20px;color:#53677f;font-size:14px}.stage-flow li+li:before{content:"→";margin-right:20px;color:#aaa}.planned-label:empty{display:none}#offering .facts:has(>div:nth-child(3)){grid-template-columns:1fr 1fr 1fr}"""

CSS += """
.lp-sample .institution-history>h2{margin:8px 0 12px}
.lp-sample .history-note{font-size:12px;color:var(--secondary);margin:8px 0 0}
.lp-sample .year-overview{table-layout:auto;width:100%;border-top:1px solid var(--text)}
.lp-sample .year-overview th,.lp-sample .year-overview td{padding:9px 10px;font-size:13px;white-space:nowrap;text-align:right;font-variant-numeric:tabular-nums;border-bottom:1px solid var(--separator)}
.lp-sample .year-overview thead th{font-size:12px;font-weight:500;color:var(--secondary)}
.lp-sample .year-overview th:first-child{text-align:left}.lp-sample .year-overview tbody th a{font-weight:650;text-decoration:none}
.lp-sample .year-overview tbody tr:hover{background:var(--surface-muted)}.lp-sample .year-overview tbody th a:after{content:" ↓";color:var(--tertiary);font-weight:400}
.lp-sample .history-year{margin:40px 0 0;scroll-margin-top:12px}
.lp-sample .history-year h3{font-size:18px;letter-spacing:-.3px;margin:0 0 4px}.lp-sample .history-year h3 span{font-size:13px;font-weight:500;color:var(--tertiary);margin-left:4px}
.lp-sample .history-total{font-size:13px;margin:0 0 12px;color:var(--secondary);line-height:1.6}
.lp-sample .history-total strong{color:var(--text);font-weight:650}.lp-sample .history-total-note{font-size:11.5px;color:var(--tertiary)}.lp-sample .history-total-note:before{content:" · "}
.lp-sample .history-table{table-layout:fixed;width:100%;border-top:1px solid var(--text)}
.lp-sample .history-table thead th{font-size:12px;font-weight:500;color:var(--secondary);padding:9px 10px}
.lp-sample .history-table th:first-child{width:50%}.lp-sample .history-table th:nth-child(2){width:22%}
.lp-sample .history-table td{min-width:0;padding:14px 10px;font-size:13px;vertical-align:top;overflow-wrap:anywhere;word-break:keep-all}
.lp-sample .history-table a{text-decoration:none}.lp-sample .history-table a:hover{text-decoration:underline}
.lp-sample .history-program{display:block;font-size:15px;font-weight:650;line-height:1.45;letter-spacing:-.2px;color:var(--text)}
.lp-sample .history-meta{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;margin-top:6px}
.lp-sample .history-state{font-size:12px;font-weight:600;color:var(--secondary)}.lp-sample .history-state.open{color:#c4322a}
.lp-sample .history-state[data-phase]:before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;margin-right:5px;vertical-align:1px;background:#c8c8cc}
.lp-sample .history-state[data-phase=open]:before{background:#c4322a}.lp-sample .history-state[data-phase=review]:before{background:#d08a1a}.lp-sample .history-state[data-phase=done]:before{background:#2f7d4f}
.lp-sample .history-scope{font-size:11px;color:var(--secondary);background:var(--surface-muted);border-radius:4px;padding:1px 6px}
.lp-sample .history-date{font-size:12px;color:var(--tertiary);margin-top:4px}.lp-sample .history-date a{color:var(--secondary)}
.lp-sample .history-amount{font-weight:650;color:var(--text);font-variant-numeric:tabular-nums}
.lp-sample .history-table ul{list-style:none;padding:0;margin:0}
.lp-sample .history-leagues{margin-top:6px!important}.lp-sample .history-leagues li{font-size:12px;color:var(--secondary);line-height:1.6}
.lp-sample .history-strategy,.lp-sample .history-more{margin-top:6px;font-size:12px}
.lp-sample .history-strategy summary,.lp-sample .history-more summary{cursor:pointer;color:var(--secondary);list-style:none;display:inline}
.lp-sample .history-strategy summary::-webkit-details-marker,.lp-sample .history-more summary::-webkit-details-marker{display:none}
.lp-sample .history-strategy summary:after,.lp-sample .history-more summary:after{content:" ▾";color:var(--tertiary)}.lp-sample details[open]>summary:after{content:" ▴"}
.lp-sample .history-strategy ul{margin-top:4px!important;padding-left:10px!important;border-left:2px solid var(--separator)}.lp-sample .history-strategy li{color:var(--secondary);line-height:1.55}.lp-sample .history-strategy li+li{margin-top:4px}
.lp-sample .history-count{display:block;font-weight:650;margin-bottom:2px}
.lp-sample .history-gps li{line-height:1.7}.lp-sample .history-gps a{color:var(--text)}
.lp-sample .history-reported{font-size:11px;color:var(--secondary);background:var(--surface-muted);border-radius:4px;padding:1px 6px;margin-left:6px;font-weight:500}
.lp-sample .history-source{font-size:11.5px;margin-top:6px}.lp-sample .history-source a{color:var(--secondary)}
.lp-sample .history-formation{display:inline-block;font-size:11.5px;margin-top:4px;color:var(--secondary)}
.lp-sample .history-empty{color:var(--tertiary)}
.lp-sample .history-caption{position:absolute;width:1px;height:1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.lp-sample details.institution-gps summary small{display:inline;margin-left:8px;font-size:12px;color:var(--tertiary)}
.lp-sample .gp-rank{list-style:none;padding:0;margin:12px 0 0;columns:3;column-gap:28px}
.lp-sample .gp-rank li{display:flex;justify-content:space-between;gap:8px;break-inside:avoid;padding:6px 0;border-bottom:1px solid var(--separator);font-size:13px}
.lp-sample .gp-rank a{text-decoration:none;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.lp-sample .gp-rank a:hover{text-decoration:underline}
.lp-sample .gp-rank span{flex-shrink:0;color:var(--tertiary);font-size:12px;font-variant-numeric:tabular-nums}
.lp-sample .inst-table{table-layout:auto;width:100%;border-top:1px solid var(--text)}
.lp-sample .inst-table th,.lp-sample .inst-table td{padding:11px 10px;font-size:13px;white-space:nowrap;text-align:right;font-variant-numeric:tabular-nums;border-bottom:1px solid var(--separator);vertical-align:middle}
.lp-sample .inst-table th:first-child,.lp-sample .inst-table td:first-child{text-align:left;width:40%}
.lp-sample .inst-table thead th{font-size:12px;font-weight:500;color:var(--secondary)}
.lp-sample .inst-table th button{all:unset;cursor:pointer}.lp-sample .inst-table th button:after{content:" ↕";color:var(--tertiary)}.lp-sample .inst-table th button[aria-sort]:after{content:""}
.lp-sample .inst-table tbody tr:hover{background:var(--surface-muted)}
.lp-sample .inst-name a{display:flex;align-items:center;gap:12px;text-decoration:none;color:var(--text)}.lp-sample .inst-name .lp-mark{width:32px;height:32px;font-size:10px;flex-shrink:0}
.lp-sample .inst-name b{display:block;font-size:14.5px;font-weight:650;white-space:normal}.lp-sample .inst-name small{display:block;font-size:11.5px;color:var(--tertiary)}
.lp-sample .inst-table em{font-style:normal;font-weight:650;color:#c4322a}
@media(max-width:600px){
.lp-sample .year-overview th,.lp-sample .year-overview td{padding:8px 4px;font-size:12px}
.lp-sample .history-table,.lp-sample .history-table tbody{display:block}
.lp-sample .history-table thead{display:none}.lp-sample .history-table tr{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);border-bottom:1px solid var(--separator);padding:14px 0;gap:10px 16px}
.lp-sample .history-table td{display:block;border:0;padding:0;min-width:0}
.lp-sample .history-table td:first-child{grid-column:1/-1}
.lp-sample .history-table td[data-label]:before{content:attr(data-label);display:block;font-size:11px;color:var(--tertiary);margin-bottom:3px}
.lp-sample .gp-rank{columns:1}
.lp-sample .inst-table thead{display:none}.lp-sample .inst-table,.lp-sample .inst-table tbody{display:block}
.lp-sample .inst-table tr{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px 8px;padding:13px 0;border-bottom:1px solid var(--separator)}
.lp-sample .inst-table td{display:block;border:0;padding:0;text-align:left;font-size:12.5px}.lp-sample .inst-table td:first-child{grid-column:1/-1;width:auto}
.lp-sample .inst-table td[data-label]:before{content:attr(data-label);display:block;font-size:11px;color:var(--tertiary)}
.lp-sample .inst-table td:nth-child(5){display:none}
}
"""

DIRECTORY_SCRIPT = """<script>(function(){const q=document.querySelector('.inst-controls input'),body=document.querySelector('.inst-table tbody');
q.addEventListener('input',()=>{const v=q.value.trim().toLowerCase();let n=0;[...body.rows].forEach(r=>{r.hidden=!!v&&!r.dataset.search.toLowerCase().includes(v);if(!r.hidden)n++});document.querySelector('#empty').hidden=n!==0});
let dir={};document.querySelectorAll('.inst-table [data-sort-key]').forEach(b=>b.addEventListener('click',()=>{const i=+b.dataset.sortKey,num=b.hasAttribute('data-numeric');dir[i]=dir[i]===-1?1:-1;const rows=[...body.rows];rows.sort((a,c)=>{let x=i?a.cells[i].dataset.sort:a.dataset.search,y=i?c.cells[i].dataset.sort:c.dataset.search;if(num){x=+x;y=+y}return (x<y?-1:x>y?1:0)*dir[i]});rows.forEach(r=>body.appendChild(r));document.querySelectorAll('.inst-table [data-sort-key]').forEach(x=>x.removeAttribute('aria-sort'));b.setAttribute('aria-sort',dir[i]===1?'ascending':'descending')}))})();</script>"""

# 40px monogram slot, like the publisher and GP logo circles in 브리프·GP rows.
INSTITUTION_MARKS = {
    'kgrowth': '성장', 'ibk': 'IBK', 'kdb': 'KDB', 'kexim': '수은', 'koreapost': '우본', 'pck_pension': '총회',
    'ktcu': '교공', 'kfinco': '전문', 'cu': '신협', 'kamco': '캠코', 'sema': '과기', 'kbiz': '중기', 'mmaa': '군공',
    'pmaa': '경찰', 'poba': '행공', 'tp': '사학', 'kfcc': 'MG', 'moel_iaci': '산재', 'moel_eif': '고용',
    'geps': '공무', 'nps': 'NPS', 'cwma': '건근', 'nh_central': '농협', 'suhyup': '수협', 'kic': 'KIC',
}


# Official symbol marks, stored in the repository (services/lp/data/logos/<code>.png,
# 96px squares cut from each institution's own site or Wikimedia) and embedded in
# the page, so a slow or blocking institution site never breaks the icon. Wide
# wordmarks are not used: squeezed into a 40px tile they are unreadable.
LOGO_DIR = Path(__file__).resolve().parents[1] / 'data' / 'logos'


def _load_logos(folder=LOGO_DIR):
    import base64
    logos = {}
    for path in sorted(folder.glob('*.png')) if folder.is_dir() else []:
        logos[path.stem] = 'data:image/png;base64,' + base64.b64encode(path.read_bytes()).decode('ascii')
    return logos


INSTITUTION_LOGOS = _load_logos()


def logo_css(html_body):
    """Background-image rules for the institution logos a page actually shows."""
    used = sorted(set(re.findall(r'data-logo="([a-z0-9_]+)"', html_body)))
    return ''.join(f'.lp-sample .lp-mark.has-logo[data-logo="{code}"]{{background-image:url({INSTITUTION_LOGOS[code]})}}'
                   for code in used if code in INSTITUTION_LOGOS)


# Tint close to each institution's own colour where it has a well-known one
# (identity_marks palette: 1 blue, 2 teal, 3 green, 4 amber, 5 red, 6 violet, 7 slate, 8 cyan).
INSTITUTION_TONES = {'koreapost': 5, 'kdb': 1, 'ibk': 1, 'kexim': 8, 'kgrowth': 2, 'nps': 1, 'kfcc': 1, 'kamco': 8}


def institution_mark(institution_id, name):
    mark = INSTITUTION_MARKS.get(institution_id)
    if mark:
        return mark
    name = re.sub(r'^(한국|대한|주식회사)', '', str(name or '')).strip()
    return name[:2] or 'LP'


LP_TYPE_LABELS = {
    'Public Pension': '공적연금', 'Fund of Funds': '모태펀드 운용기관', 'Policy Fund of Funds': '정책펀드 운용기관',
    'Policy Bank': '정책금융기관', 'Public Fund': '공공기금', 'Mutual Aid Association': '공제회',
    'Mutual Aid/Industry Association': '공제회', 'Mutual Finance': '상호금융', 'Sovereign Wealth Fund': '국부펀드',
    'Policy Finance Institution': '정책금융기관', 'Public Agency': '공공기관', 'Regional Public Agency': '지역 공공기관',
    'Public Fund / OCIO Mandate': '공공기금',
}


def _load_institution_profiles(path=ROOT / 'data' / 'lp_institutions.csv'):
    """Type and official links per institution code; empty when the master is unreadable."""
    import csv
    try:
        with open(path, encoding='utf-8') as handle:
            return {row['lp_code']: row for row in csv.DictReader(handle) if row.get('lp_code')}
    except (OSError, KeyError):
        return {}


INSTITUTION_PROFILES = _load_institution_profiles()


def institution_title_names(institution_id, name):
    """The institution's own names, removed from program titles shown next to the institution."""
    profile = INSTITUTION_PROFILES.get(institution_id, {})
    aliases = [a.strip() for a in profile.get('aliases', '').split(';')]
    return [name, profile.get('lp_name', ''), *[a for a in aliases if re.search(r'[가-힣]{3,}', a)]]


def institution_header_html(institution_id, title, summary):
    """Institution page header: tile, name, type, counts and official links."""
    profile = INSTITUTION_PROFILES.get(institution_id, {})
    kind = LP_TYPE_LABELS.get(profile.get('lp_type', ''), '')
    links = []
    for label, key in (('공식 홈페이지', 'homepage_url'), ('출자 공고 게시판', 'notice_url')):
        url = profile.get(key, '')
        if url.startswith('https://') or url.startswith('http://'):
            links.append(f'<a href="{h(url)}" target="_blank" rel="noopener noreferrer">{label} ↗</a>')
    tile = institution_mark_html(institution_id, title).replace('class="lp-mark', 'class="lp-mark lp-mark-large', 1)
    return (f'<header class="institution-header">{tile}<div class="institution-heading">'
            + (f'<span class="institution-kind">{h(kind)}</span>' if kind else '')
            + f'<h1>{h(title)}</h1><p>{summary}</p>'
            + (f'<div class="institution-links">{"".join(links)}</div>' if links else '')
            + '</div></header>')


def institution_mark_html(institution_id, name):
    """40px identity tile shared with GP: symbol logo when one reads well, else a tinted label."""
    label = institution_mark(institution_id, name)
    tone = INSTITUTION_TONES.get(institution_id) or mark_tone(str(institution_id or name))
    if institution_id in INSTITUTION_LOGOS:
        return (f'<span class="lp-mark has-logo" data-logo="{h(institution_id)}" data-tone="{tone}" '
                f'data-label-length="{len(label)}" aria-hidden="true"><span>{h(label)}</span></span>')
    return f'<span class="lp-mark" data-tone="{tone}" data-label-length="{len(label)}" aria-hidden="true"><span>{h(label)}</span></span>'


def service_header(path=None):
    """Same header as 브리프 and GP: service title and section tabs."""
    on_matrix = str(path or '') == 'institution-gp-matrix.html' or str(path or '').startswith('selected-gp-')
    on_institutions = str(path or '').startswith('institution') and not on_matrix
    tab = lambda label, href, active: (f'<a class="brief-section-tab{" active" if active else ""}" href="{href}"'
                                       + (' aria-current="page"' if active else '') + f'>{label}</a>')
    return ('<header class="app-header lp-app-header"><div class="service-bar"><strong class="service-title">LP</strong></div>'
            '<nav class="brief-section-tabs" aria-label="LP 메뉴">'
            + tab('출자사업', 'index.html', not on_institutions and not on_matrix)
            + tab('출자기관', 'institution-directory.html', on_institutions)
            + tab('운용사', 'institution-gp-matrix.html', on_matrix) + '</nav></header>')


def shell(title, body, as_of, description='', path=None):
    sample_css = (Path(__file__).with_name('lp_sample.css')).read_text()
    if 'board-wrap' in body or 'matrix-wrap' in body:
        try:
            from .lp_program_board import BOARD_CSS
        except ImportError:
            from lp_program_board import BOARD_CSS
        sample_css += BOARD_CSS
    newsletter_url = h(os.environ.get('NEWSLETTER_PUBLIC_URL', 'https://kpef-newsletter.vercel.app').rstrip('/'))
    gp_url = h(os.environ.get('GP_PUBLIC_URL', 'https://kpef-gp.vercel.app').rstrip('/'))
    lp_url = os.environ.get('LP_PUBLIC_URL', 'https://kpef-lp.vercel.app').rstrip('/')
    description = description or '국내 기관전용 사모펀드 출자사업 공고·일정·선정 운용사를 공식 원문 기준으로 정리합니다.'
    meta = (f'<meta name="description" content="{h(description)}"><meta property="og:type" content="website">'
            f'<meta property="og:title" content="{h(title)} · LP"><meta property="og:description" content="{h(description)}">'
            + (f'<link rel="canonical" href="{h(lp_url)}/{h(path)}"><meta property="og:url" content="{h(lp_url)}/{h(path)}">' if path is not None else ''))
    return f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><title>{h(title)} · LP</title>{meta}<link rel="stylesheet" href="/assets/service.css"><style>{CSS}\n{sample_css}\n{MARK_CSS}{LOGO_TILE_CSS}{logo_css(body)}</style></head><body class="lp-sample"><main>{service_header(path)}{body}</main><nav class="bottom-nav" aria-label="하단 메뉴"><a href="{newsletter_url}/"><span aria-hidden="true" class="nav-dot nav-icon-brief"></span><strong>브리프</strong></a><a class="active" aria-current="page" href="index.html"><span aria-hidden="true" class="nav-dot nav-icon-lp"></span><strong>LP</strong></a><a href="{gp_url}/"><span aria-hidden="true" class="nav-dot nav-icon-gp"></span><strong>GP</strong></a></nav></body></html>'

NEW_NOTICE_DAYS = 7
RECENT_NOTICE_DAYS = 60
LOGO_TILE_CSS = ('.lp-sample .lp-mark.has-logo[data-logo]{background-color:#fff;background-repeat:no-repeat;'
                 'background-position:center;background-size:72%}')
MARK_CSS = (mark_css('.lp-mark', scope='.lp-sample') + mark_css('.lp-mark-large', size=56, radius=14, scope='.lp-sample')
            + '.lp-sample .lp-mark-large{font-size:17px}.lp-sample .lp-mark-large[data-label-length="3"],'
            '.lp-sample .lp-mark-large[data-label-length="4"]{font-size:14px}')
PUBLIC_NOTICE_CONTEXT_VERSION = 'lp-public-notice-context-v1'


def public_notice_context(programs, as_of, commitments=None):
    """LP -> GP public contract: official selection results only (no press-reported
    results, no candidates). Same row shape GP's hydrate_gp_lp_context.py reads."""
    lp_url = os.environ.get('LP_PUBLIC_URL', 'https://kpef-lp.vercel.app').rstrip('/')
    rows = []
    for p in programs:
        if not p.get('selected_gps'):
            continue
        result_dates = [e['date'] for e in p['events'] if e['type'] in ('최종 선정', '선정 결과')]
        rows.append({
            'lpCode': p['institution_id'],
            'lpName': p['institution_name'],
            'noticeId': p['id'],
            'title': p.get('public_title') or p['title'],
            'programName': p.get('list_title') or p.get('public_title') or p['title'],
            'eventType': 'final_selection',
            'eventDate': max(result_dates) if result_dates else max(e['date'] for e in p['events']),
            'announcedDate': min(e['date'] for e in p['events']),
            'noticeUrl': f'{lp_url}/program-{p["id"]}.html',
            'assetClass': 'PE·VC' if p.get('mixed_scope') else 'PE',
            'selectedGpNames': list(dict.fromkeys(g['name'] for g in p['selected_gps'])),
        })
    rows.sort(key=lambda r: (r['eventDate'], r['noticeId']), reverse=True)
    # LP -> Brief (E-3): every program's official stage dates and the
    # institution pages that exist, so Brief links only to real pages.
    institutions = sorted({p['institution_id']: p['institution_name'] for p in programs}.items())
    return {'schemaVersion': PUBLIC_NOTICE_CONTEXT_VERSION, 'reportDate': str(as_of)[:10], 'notices': rows,
            'programs': brief_links.program_rows(programs, lp_url),
            'institutions': [{'lpCode': code, 'lpName': name, 'url': f'{lp_url}/institution-{code}.html'}
                             for code, name in institutions],
            # LP -> GP (E-3 step 3): reviewed formation/commitment facts.
            'fundCommitments': fund_commitments.context_rows(programs, commitments or {}, lp_url)}


def build(data, out, gp_profiles=None):
    validate(data)
    profile_index = gp_profile_index(gp_profiles)
    out.mkdir(parents=True, exist_ok=True)
    as_of = data['as_of']
    briefs = data.get('brief_context') if brief_links.valid_context(data.get('brief_context')) else None
    commitments = data.get('fund_commitments') or {}
    try:
        from .lp_program_detail import render_detail_body, display_status, STATUS_ORDER, RESULT_STATUSES, clean_title
        from . import lp_program_board as board
    except ImportError:
        from lp_program_detail import render_detail_body, display_status, STATUS_ORDER, RESULT_STATUSES, clean_title
        import lp_program_board as board
    # One public name per institution: the most used stored name, then the shortest.
    names = defaultdict(list)
    for p in data['programs']:
        names[p['institution_id']].append(p['institution_name'])
    canonical = {k: min(set(v), key=lambda n: (-v.count(n), len(n), n)) for k, v in names.items()}
    # Render from shallow copies so stored evidence keeps its source wording.
    latest = lambda p: max(e['date'] for e in p['events'])
    programs = sorted(({**p, 'institution_name': canonical[p['institution_id']]} for p in data['programs']),
                      key=latest, reverse=True)
    # Press-reported results (labelled) and joint PE·VC recruitment, on render copies only.
    reported = data.get('reported_results') or {}
    for p in programs:
        if not (p.get('selected_gps') or p.get('preferred_gps')) and p['id'] in reported:
            p['reported_result'] = reported[p['id']]
        p['mixed_scope'] = bool(re.search(r'벤처|신기술|VC', str(p.get('asset_scope') or '')))
        p['credit_scope'] = str(p.get('asset_scope') or '') == '크레딧'
    # A recruitment notice with no parsed deadline is not shown as current after 30 days.
    as_of_day = date.fromisoformat(str(as_of)[:10])
    stale_before = (as_of_day - timedelta(days=30)).isoformat()
    for p in programs:
        status = display_status(p['status'])
        last_date = latest(p)
        deadline_day = str(p.get('deadline') or '')[:10]
        if status == '접수 중' and deadline_day and deadline_day < as_of_day.isoformat():
            status = '접수 마감'
        if status == '모집 공고' and last_date < stale_before:
            status = '공고'
        reported_result = p.get('reported_result')
        if reported_result and status not in RESULT_STATUSES:
            # A press-reported outcome is a result, not an open 접수 마감 row.
            status = '선정 없음' if reported_result['stage'] == '선정 없음' else '결과 보도'
        p['display_status'] = status
        if reported_result and status in ('결과 보도', '선정 없음'):
            p['activity_date'] = reported_result['reported_at'][:10]
        elif p['selected_gps'] or status == '선정 완료':
            p['activity_date'] = max((e['date'] for e in p['events'] if e['type'] in ('선정 결과', '최종 선정')),
                                     default=last_date)
        elif status == '접수 마감' and deadline_day and deadline_day <= as_of_day.isoformat():
            p['activity_date'] = deadline_day
        else:
            p['activity_date'] = last_date
    # Reader-facing names: curated short names win; otherwise the cleaned source title.
    # Identical names within one institution are told apart by the notice month.
    for p in programs:
        p['public_title'] = clean_title(p['title'], institution_title_names(p['institution_id'], p['institution_name']))
        p['list_title'] = p.get('display_title') or p['public_title']
    seen = defaultdict(list)
    for p in programs:
        seen[(p['institution_id'], p['list_title'])].append(p)
    for group in seen.values():
        if len(group) > 1:
            for p in group:
                first = min(e['date'] for e in p['events'])
                when = f"{int(first[5:7])}월 공고" if first[:4] == str(as_of)[:4] else f"{first[:4]}년 {int(first[5:7])}월 공고"
                p['list_title'] += f' · {when}'
                p['public_title'] += f' · {when}'
    open_now = sorted((p for p in programs if p['display_status'] == '접수 중'),
                      key=lambda p: (p.get('deadline') or '9999', p['id']))
    other = [p for p in programs if p['display_status'] != '접수 중']
    programs = open_now + other
    def short_date(value):
        y, m, d = str(value)[:10].split('-')
        return f'{m}.{d}' if y == str(as_of)[:4] else f'{y}.{m}.{d}'
    gp_programs, institutions = defaultdict(list), defaultdict(list)
    gp_index = {}
    for p in programs:
        institutions[p['institution_id']].append(p)
        for gp in p['selected_gps']:
            key = gp.get('master_id') or gp.get('id')
            if not key or not re.fullmatch(r'[a-zA-Z0-9_-]+', str(key)):
                raise ValueError('GP requires stable safe key')
            gp['page_key'] = str(key)
            gp_index[str(key)] = gp
            gp_programs[str(key)].append((p, gp))
    def list_amount(p):
        amount = f"{p['commitment_amount_krw']/100000000:,.0f}억원" if p.get('commitment_amount_krw') else ''
        amount = p.get('list_commitment_label') or p.get('commitment_label') or amount
        if '미확인' in amount:
            # A total that is not this PE track's allocation is not a list amount.
            amount = ''
        if not amount and p.get('per_fund_amount_krw'):
            # No total in the notice, but a per-fund commitment: show that, labelled.
            amount = f"펀드당 {p['per_fund_amount_krw']/100000000:,.0f}억원" + (f" {p['per_fund_qualifier']}" if p.get('per_fund_qualifier') else '')
        return amount
    def row(p):
        status = p['display_status']
        last = max(p['events'], key=lambda e:e['date'])
        dday = ''
        reported = p.get('reported_result')
        if p['selected_gps']:
            timing = f"{short_date(p['activity_date'])} 선정 · {len(p['selected_gps'])}개사"
        elif reported:
            count = len(reported['managers'])
            outcome = '선정 없음' if not count else (f'{count}개사' if reported['complete'] else f'확인 {count}개사')
            timing = f"{short_date(reported['reported_at'])} 보도 · {outcome}"
        elif status in ('1차 심사 결과', '우선협상대상자', '접수 결과') and (
                not p.get('deadline') or last['date'] > str(p['deadline'])[:10]):
            # After the deadline the latest stage is what readers need.
            names = p.get('preferred_gps') if status == '우선협상대상자' else p.get('shortlisted_gps')
            timing = f"{short_date(last['date'])} {status}" + (f" · {len(set(names))}개사" if names else '')
        elif p.get('deadline'):
            timing = f"{short_date(p['deadline'])} 마감"
            if status == '접수 중':
                dday = f'<span class="program-dday" data-lp-dday="{h(str(p["deadline"])[:10])}"></span>'
        elif p['status'] in ('선정 결과 발표', '선정 완료'):
            timing = f"{short_date(last['date'])} 결과 발표"
        else:
            timing = f"{short_date(last['date'])} 공고"
        # A notice first published within the last week is marked new; the page
        # script drops the mark when the week ends before the next publication.
        first = min(e['date'] for e in p['events'])[:10]
        new_until = (date.fromisoformat(first) + timedelta(days=NEW_NOTICE_DAYS)).isoformat()
        fresh = (f'<span class="program-new" data-lp-new-until="{h(new_until)}">새 공고</span>'
                 if status not in RESULT_STATUSES and status != '공고' and new_until > str(as_of)[:10] else '')
        amount = list_amount(p)
        return f'<article class="program" data-phase="{board.phase(status)}" data-status="{h(status)}" data-institution="{h(p["institution_id"])}" data-search="{h(p["title"] + " " + p["list_title"] + " " + " ".join(g["name"] for g in p.get("selected_gps") or []))}"><a class="program-link" href="program-{h(p["id"])}.html">{institution_mark_html(p["institution_id"], p["institution_name"])}<div class="program-body"><div class="program-top"><span class="program-institution">{h(p["institution_name"])}{" · PE·VC 공동" if p.get("mixed_scope") else " · 크레딧" if p.get("credit_scope") else ""}{fresh}</span><span data-phase="{board.phase(status)}" class="program-status{' open' if status == '접수 중' else ''}">{h(status)}</span></div><h2 class="program-title">{h(p["list_title"])}</h2><div class="program-bottom"><span>{h(amount)}</span><span>{h(timing)}{dday}</span></div></div></a></article>'
    options = ''.join(f'<option value="{h(k)}">{h(v[0]["institution_name"])}</option>' for k,v in institutions.items())
    shown = {p['display_status'] for p in programs}
    body = f'<header class="list-header"><p class="result-summary"><span id="count">{len(programs)}개 사업</span> · <a class="list-link" href="institution-directory.html">출자기관 {len(institutions)}곳</a></p></header><div class="controls index-controls"><input aria-label="사업 검색" placeholder="기관·사업·운용사 검색"><select aria-label="출자기관"><option value="">모든 기관</option>{options}</select></div>'
    body += f'<div class="board-bar">{board.phase_tabs(programs)}</div>'
    # Use the activity date readers see, including an actual deadline or press result.
    ordered = sorted(other, key=lambda p: (-date.fromisoformat(p['activity_date'][:10]).toordinal(), p['id']))
    recent_cutoff = (as_of_day - timedelta(days=RECENT_NOTICE_DAYS)).isoformat()
    sections = (('접수 중', open_now),
                ('최근 공고·결과', [p for p in ordered if p['activity_date'] >= recent_cutoff]),
                ('지난 공고·결과', [p for p in ordered if p['activity_date'] < recent_cutoff]))
    for label, group in sections:
        if group:
            body += f'<section class="program-section"><h2 class="section-title">{h(label)} <span>{len(group)}</span></h2>' + ''.join(row(p) for p in group) + '</section>'
    body += '<p id="empty" hidden>조건에 맞는 사업이 없습니다.</p>'
    body += board.board_table(programs, list_amount, institution_mark_html) + board.BOARD_SCRIPT
    (out/'index.html').write_text(shell('출자사업',body,as_of,path=''))
    for p in programs:
        urls = {}
        for gp in p['selected_gps']:
            url = gp_profile_url(gp, profile_index)
            if url:
                urls[gp['name']] = url
        others = list(p.get('preferred_gps') or []) + list(p.get('shortlisted_gps') or [])
        others += list((p.get('reported_result') or {}).get('managers') or [])
        for name in others:
            url = gp_profile_url(name, profile_index)
            if url:
                urls.setdefault(name, url)
        p['gp_profile_urls'] = urls
        detail_body = render_detail_body(p, as_of)
        detail_body += fund_commitments.formation_section_html(p, commitments.get(p['id']))
        if briefs:
            detail_body += brief_links.related_briefs_html(
                briefs['programs'].get(p['id']),
                '브리프가 이 출자사업의 같은 기관·단계 공식 원문과 날짜가 맞는다고 확인한 기사입니다.')
        (out/f'program-{p["id"]}.html').write_text(shell(p['public_title'], detail_body, as_of,
            description=f"{p['institution_name']} · {p['public_title']} · {display_status(p['status'])}. 모집 일정과 선정 운용사를 공식 원문과 함께 정리합니다.",
            path=f'program-{p["id"]}.html'))
    # The same manager selected by different LPs: one history on every existing page.
    # Grouped by reviewed GP master ID or by the exact name ignoring spaces; spelling
    # variants stay separate until a reviewed identity links them.
    parent = {}
    def find(x):
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x
    for key, entries in gp_programs.items():
        for _, gp in entries:
            ids = [f'k:{key}', 'n:' + gp_name_key(gp['name'])]
            if gp.get('master_id'):
                ids.append(f"m:{gp['master_id']}")
            for other in ids[1:]:
                parent[find(other)] = find(ids[0])
    histories = defaultdict(list)
    for key, entries in gp_programs.items():
        histories[find(f'k:{key}')].extend(entries)
    def selection_count(group):
        return len({gp_name_key(g['name']) for p in group for g in p['selected_gps']})
    def gp_links(group):
        names = {}
        for p in group:
            for g in p['selected_gps']:
                names.setdefault(gp_name_key(g['name']), g)
        return ''.join(f'<li><a href="selected-gp-{h(g["page_key"])}.html">{h(g["name"])}</a></li>' for g in names.values())
    def year_overview(years, ordered_years, anchor, year_label, own_names):
        """Year-by-year comparison that doubles as the jump navigation."""
        eok = lambda v: f'{v / 100_000_000:,.0f}억원'
        empty = '<span class="history-empty">—</span>'
        rows = ''
        for year in ordered_years:
            programs_y = years[year]
            totals, counted, _ = year_funding_totals(programs_y, own_names) if year else ({}, 0, {})
            planned = sum(totals.values()) if counted else 0
            done = sum(board.phase(p['display_status']) == 'done' for p in programs_y)
            gps = len({gp_name_key(g['name']) for p in programs_y for g in p['selected_gps']})
            # Press-reported names count separately and stay labelled; never added to official.
            reported_gps = len({gp_name_key(name) for p in programs_y if not p['selected_gps']
                                for name in (p.get('reported_result') or {}).get('managers') or []})
            cells = ([f'{gps}곳'] if gps else []) + ([f'보도 기준 {reported_gps}곳'] if reported_gps else [])
            rows += (f'<tr><th scope="row"><a href="#{anchor(year)}">{year_label(year)}</a></th>'
                     f'<td>{len(programs_y)}건</td><td>{done}건</td>'
                     f'<td>{eok(planned) if planned else empty}</td>'
                     f'<td>{h(" · ".join(cells)) if cells else empty}</td></tr>')
        return ('<nav class="history-years" aria-label="모집 공고 연도"><table class="year-overview">'
                '<thead><tr><th scope="col">모집 연도</th><th scope="col">출자사업</th><th scope="col">결과 발표</th>'
                '<th scope="col">PE 출자 예정</th><th scope="col">선정 운용사</th></tr></thead>'
                f'<tbody>{rows}</tbody></table></nav>'
                '<p class="history-note">PE 출자 예정: PE 전용 모집 공고에 적힌 예정액 합계 (PE·VC 공동 모집·크레딧·재공고 제외, 실제 약정액 아님)</p>')
    def institution_history(group):
        own_names = institution_title_names(group[0]['institution_id'], group[0]['institution_name'])
        years = defaultdict(list)
        recruitment = {}
        for p in group:
            original = _recruitment_notice(p)
            recruitment[p['id']] = original
            years[original['date'][:4] if original else None].append(p)
        ordered_years = sorted((y for y in years if y is not None), reverse=True)
        if None in years:
            ordered_years.append(None)
        year_label = lambda year: f'{year}년' if year else '모집 연도 미확인'
        anchor = lambda year: 'recruitment-' + (year or 'undated')
        body = ('<section class="institution-history" aria-labelledby="institution-history-title">'
                '<h2 id="institution-history-title">연도별 출자사업</h2>'
                + year_overview(years, ordered_years, anchor, year_label, own_names))
        empty = '<span class="history-empty">—</span>'
        for year in ordered_years:
            body += (f'<section class="history-year" id="{anchor(year)}"><h3>{year_label(year)} <span>{len(years[year])}건</span></h3>'
                     + (year_funding_summary(years[year], own_names) if year else '') +
                     '<table class="history-table"><caption class="history-caption">'
                     + year_label(year) + ' 출자사업 비교</caption><thead><tr>'
                     '<th scope="col">출자사업</th><th scope="col">출자 예정액 · 리그</th>'
                     '<th scope="col">선정 운용사</th></tr></thead><tbody>')
            # Preserve open/nearest-deadline priority, then latest sourced stage.
            ordered = sorted(years[year], key=lambda p: (
                p['status'] != '접수 중', (p.get('deadline') or '9999') if p['status'] == '접수 중' else '',
                -date.fromisoformat(latest(p)).toordinal(), p['id']))
            for p in ordered:
                url = f'program-{h(p["id"])}.html'
                original = recruitment[p['id']]
                dates = [source(original['url'], '모집 ' + original['date'].replace('-', '.'))
                         if original else '모집 공고일 미확인']
                last = max(p['events'], key=lambda e: (e['date'], e['url']))
                if not original or last['url'] != original['url']:
                    dates.append(source(last['url'], last['type'] + ' ' + last['date'].replace('-', '.')))
                status = p['display_status']
                # Final/intermediate results keep their actual stage date above;
                # an old application deadline must not stand in for that date.
                show_deadline = p.get('deadline') and not p['selected_gps'] and (
                    status in ('접수 중', '접수 마감', '모집 공고', '공고')
                    or last['date'] <= str(p['deadline'])[:10]) and not p.get('reported_result')
                timing = ' · ' + short_date(p['deadline']) + ' 마감' if show_deadline else ''
                if p.get('reported_result'):
                    timing = ' · ' + short_date(p['reported_result']['reported_at']) + ' 보도'
                scope = ('<span class="history-scope">PE·VC 공동 모집</span>' if p.get('mixed_scope')
                         else '<span class="history-scope">크레딧</span>' if p.get('credit_scope') else '')
                amount = _history_amount(p)
                amount_html = f'<span class="history-amount">{h(amount)}</span>' if amount else empty
                strategies, leagues = [], []
                objective = p.get('primary_investment') or {}
                if str(objective.get('source_url') or '').startswith('https://'):
                    items = objective.get('items') or [objective.get('text')]
                    for item in items:
                        if isinstance(item, str) and item.strip() and not re.search(r'미확인\s*$', item):
                            strategies.append(source(objective['source_url'], item))
                for segment in p.get('segments') or []:
                    name = segment.get('name')
                    if isinstance(name, str) and name.strip() and not re.search(r'미확인|미정', name):
                        segment_amount = segment.get('amount_krw')
                        if (isinstance(segment_amount, (int, float)) and not isinstance(segment_amount, bool)
                                and 0 < segment_amount < float('inf')):
                            name = f'{name} · {segment_amount / 100_000_000:,.0f}억원'
                        leagues.append(h(name))
                league_html = ('<ul class="history-leagues">' + ''.join(
                    f'<li>{item}</li>' for item in dict.fromkeys(leagues)) + '</ul>') if leagues else ''
                strategy_html = ('<details class="history-strategy"><summary>투자 대상</summary><ul>' + ''.join(
                    f'<li>{item}</li>' for item in dict.fromkeys(strategies)) + '</ul></details>') if strategies else ''
                names = {}
                for g in p['selected_gps']:
                    names.setdefault(gp_name_key(g['name']), g)
                links = [f'<a href="selected-gp-{h(g["page_key"])}.html">{h(g["name"])}</a>' for g in names.values()]
                if links:
                    shown, rest = links[:4], links[4:]
                    selected_html = (f'<span class="history-count">{len(links)}곳</span>'
                                     '<ul class="history-gps">' + ''.join(f'<li>{x}</li>' for x in shown) + '</ul>')
                    if rest:
                        selected_html += (f'<details class="history-more"><summary>외 {len(rest)}곳</summary>'
                                          '<ul class="history-gps">' + ''.join(f'<li>{x}</li>' for x in rest) + '</ul></details>')
                    origins = dict.fromkeys(g['source_url'] for g in p['selected_gps'])
                    selected_html += '<div class="history-source">' + ' · '.join(
                        source(origin, '선정 원문') for origin in origins) + '</div>'
                    # Officially sourced formed funds (E-3 step 3) -> program #formation.
                    selected_html += fund_commitments.institution_row_html(p, commitments.get(p['id']), len(links))
                elif (p.get('reported_result') or {}).get('managers'):
                    # Press-reported roster: plain names (no GP history link), labelled and sourced.
                    reported = p['reported_result']
                    plain = [h(name) for name in dict.fromkeys(reported['managers'])]
                    shown, rest = plain[:4], plain[4:]
                    count = f'{len(plain)}곳' if reported.get('complete') else f'확인 {len(plain)}곳'
                    selected_html = (f'<span class="history-count">{count}<span class="history-reported">보도 기준</span></span>'
                                     '<ul class="history-gps">' + ''.join(f'<li>{x}</li>' for x in shown) + '</ul>')
                    if rest:
                        selected_html += (f'<details class="history-more"><summary>외 {len(rest)}곳</summary>'
                                          '<ul class="history-gps">' + ''.join(f'<li>{x}</li>' for x in rest) + '</ul></details>')
                    selected_html += '<div class="history-source">' + ' · '.join(
                        source(str(s.get('url') or ''), f"{s['publisher']} 보도") for s in reported.get('sources') or []) + '</div>'
                elif (p.get('reported_result') or {}).get('stage') == '선정 없음':
                    selected_html = '<span class="history-count">선정 없음<span class="history-reported">보도 기준</span></span>'
                else:
                    selected_html = empty
                body += (f'<tr data-program-id="{h(p["id"])}"><td><a class="history-program" href="{url}">{h(p["list_title"])}</a>'
                         f'<div class="history-meta"><span data-phase="{board.phase(status)}" class="history-state{" open" if status == "접수 중" else ""}">'
                         f'{h(status + timing)}</span>{scope}</div>'
                         f'<div class="history-date">{"<span> · </span>".join(dates)}</div>{strategy_html}</td>'
                         f'<td data-label="출자 예정액 · 리그">{amount_html}{league_html}</td>'
                         f'<td data-label="선정 운용사">{selected_html}</td></tr>')
            body += '</tbody></table></section>'
        return body + '</section>'
    def gp_ranking(group):
        """Managers this institution selected, most frequent first."""
        counts, display, latest_day = defaultdict(int), {}, {}
        for p in group:
            seen = set()
            for g in p['selected_gps']:
                key = gp_name_key(g['name'])
                if key in seen:
                    continue
                seen.add(key)
                counts[key] += 1
                display.setdefault(key, g)
                day = max(e['date'] for e in p['events'])[:4]
                latest_day[key] = max(latest_day.get(key, ''), day)
        order = sorted(counts, key=lambda k: (-counts[k], -int(latest_day[k] or 0), display[k]['name']))
        return '<ol class="gp-rank">' + ''.join(
            f'<li><a href="selected-gp-{h(display[k]["page_key"])}.html">{h(display[k]["name"])}</a>'
            f'<span>{counts[k]}회 · {latest_day[k]}</span></li>' for k in order) + '</ol>'
    for key,group in institutions.items():
        title=group[0]['institution_name']
        selected = selection_count(group)
        summary = f'출자사업 {len(group)}건' + (f' · 선정 운용사 {selected}곳' if selected else '')
        body=f'<a class="back" href="institution-directory.html">← 출자기관</a>{institution_header_html(key, title, summary)}'
        body += institution_history(group)
        if selected:
            body += (f'<details class="institution-gps"><summary><h2>선정 운용사 <span>{selected}곳</span></h2>'
                     '<small>선정 횟수순</small></summary>' + gp_ranking(group) + '</details>')
        if briefs:
            body += brief_links.related_briefs_html(
                briefs['institutions'].get(key), '최근 브리프에서 이 기관으로 확인된 기사입니다.')
        (out/f'institution-{key}.html').write_text(shell(title,body,as_of,description=f'{title}의 기관전용 사모펀드 출자사업 {summary}.',path=f'institution-{key}.html'))
    directory = sorted(institutions.items(), key=lambda kv: max(max(e['date'] for e in p['events']) for p in kv[1]), reverse=True)
    rows = ''
    for key, group in directory:
        selected = selection_count(group)
        last = max(max(e['date'] for e in p['events']) for p in group)[:10]
        active = sum(board.phase(p['display_status']) in ('open', 'review') for p in group)
        seen = sorted({(_recruitment_notice(p) or {'date': ''})['date'][:4] for p in group} - {''})
        span = f'{seen[0]}–{seen[-1]}' if len(seen) > 1 else (seen[0] if seen else '—')
        kind = LP_TYPE_LABELS.get(INSTITUTION_PROFILES.get(key, {}).get('lp_type', ''), '')
        name = group[0]['institution_name']
        rows += (f'<tr data-search="{h(name)}"><td class="inst-name"><a href="institution-{h(key)}.html">'
                 f'{institution_mark_html(key, name)}<span><b>{h(name)}</b>'
                 + (f'<small>{h(kind)}</small>' if kind else '') + '</span></a></td>'
                 f'<td data-sort="{len(group)}" data-label="출자사업">{len(group)}건</td>'
                 f'<td data-sort="{active}" data-label="진행 중">{f"<em>{active}건</em>" if active else "—"}</td>'
                 f'<td data-sort="{selected}" data-label="선정 운용사">{f"{selected}곳" if selected else "—"}</td>'
                 f'<td data-sort="{h(span)}" data-label="수록 연도">{h(span)}</td>'
                 f'<td data-sort="{h(last)}" data-label="최근 공고·결과">{h(last.replace("-", "."))}</td></tr>')
    head = ''.join(f'<th scope="col"><button type="button" data-sort-key="{i}"{" data-numeric" if n else ""}>{label}</button></th>'
                   for i, (label, n) in enumerate((('출자기관', False), ('출자사업', True), ('진행 중', True),
                                                   ('선정 운용사', True), ('수록 연도', False), ('최근 공고·결과', False))))
    body = (f'<header class="list-header"><p class="result-summary">출자기관 {len(directory)}곳 · 출자사업 {len(programs)}건</p></header>'
            '<div class="controls inst-controls"><input type="search" aria-label="출자기관 검색" placeholder="출자기관 검색"></div>'
            f'<table class="inst-table"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>'
            '<p id="empty" hidden>조건에 맞는 출자기관이 없습니다.</p>' + DIRECTORY_SCRIPT)
    (out/'institution-directory.html').write_text(shell('출자기관', body, as_of, description='기관전용 사모펀드 출자사업을 공고한 출자기관 목록입니다.', path='institution-directory.html'))
    matrix_groups = []
    for root, entries in histories.items():
        unique = list({p['id']: (p, g) for p, g in entries}.values())
        display = min((g for _, g in unique), key=lambda g: (g['name'], g['page_key']))
        matrix_groups.append((display, unique))
    (out/'institution-gp-matrix.html').write_text(shell('운용사별 선정', board.gp_matrix(matrix_groups, as_of), as_of,
        description='출자기관별 공식 선정 운용사를 모집 연도와 함께 비교합니다.', path='institution-gp-matrix.html'))
    for key,group in gp_programs.items():
        gp=gp_index[key]
        merged = list({p['id']: (p, g) for p, g in sorted(histories[find(f'k:{key}')], key=lambda pg: max(e['date'] for e in pg[0]['events']), reverse=True)}.values())
        profile = gp_profile_url(gp, profile_index) or next((u for u in (gp_profile_url(g, profile_index) for _, g in merged) if u), None)
        profile_link = f'<p><a class="gp-profile-link" href="{h(profile)}">GP 프로필 보기 →</a></p>' if profile else ''
        institutions_hit = len({p['institution_id'] for p, _ in merged})
        body = (f'<a class="back" href="institution-gp-matrix.html">← 운용사</a><header><div class="eyebrow">운용사 · 출자사업 선정 이력</div>'
                f'<h1>{h(gp["name"])}</h1><p>공식 선정 {len(merged)}건 · 출자기관 {institutions_hit}곳</p>{profile_link}</header>'
                + board.gp_history_table(merged, institution_mark_html)
                + '<p class="muted">공식 선정 결과 원문 기준입니다. 보도 기준 명단은 포함하지 않습니다.</p>')
        (out/f'selected-gp-{key}.html').write_text(shell(gp['name'],body,as_of,description=f"{gp['name']}의 출자사업 선정 이력 {len(merged)}건.",path=f'selected-gp-{key}.html'))
    return {'programs':len(programs),'institutions':len(institutions),'gps':len(gp_programs),'as_of':as_of,
            'public_notice_context': public_notice_context(programs, as_of, commitments)}

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--input',type=Path,required=True);parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    print(json.dumps(build(json.loads(args.input.read_text()),args.out),ensure_ascii=False))
