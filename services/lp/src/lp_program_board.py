"""Comparison views: the program table on 출자사업 and the GP × LP selection matrix.

Both views render only fields the publication already verified. Blank cells
mean the official notice did not state the value; nothing is estimated.
"""

from collections import defaultdict
from html import escape
import re

PHASES = (('all', '전체'), ('open', '접수 중'), ('review', '심사 중'), ('done', '결과 발표'))
_REVIEW = ('접수 마감', '접수 결과', '1차 심사 결과', '우선협상대상자')
_DONE = ('선정 완료', '결과 보도', '선정 없음')


def h(value):
    return escape(str(value), quote=True)


def phase(status):
    if status == '접수 중':
        return 'open'
    if status in _REVIEW:
        return 'review'
    if status in _DONE:
        return 'done'
    return 'notice'


def _day(value):
    value = str(value or '')[:10]
    return value if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) else ''


def _dot(value):
    return value.replace('-', '.') if value else ''


def announced_day(program):
    notices = [e['date'] for e in program['events'] if e['type'] in ('모집 공고', '최초 모집 공고')]
    return _day(min(notices) if notices else min(e['date'] for e in program['events']))


def result_day(program):
    days = [e['date'] for e in program['events'] if e['type'] in ('선정 결과', '최종 선정')]
    if days:
        return _day(max(days))
    reported = program.get('reported_result')
    return _day(reported['reported_at']) if reported else ''


def _cell(text, sort='', label='', cls=''):
    attrs = f' data-sort="{h(sort)}"' if sort != '' else ''
    attrs += f' data-label="{h(label)}"' if label else ''
    attrs += f' class="{cls}"' if cls else ''
    return f'<td{attrs}>{text}</td>'


def _won(label):
    """Sort key in 억원 from a verified amount label; 0 when not stated."""
    found = re.search(r'([\d,]+(?:\.\d+)?)\s*억', label or '')
    if found:
        return float(found[1].replace(',', ''))
    found = re.search(r'([\d,]+(?:\.\d+)?)\s*조', label or '')
    return float(found[1].replace(',', '')) * 10000 if found else 0


def _amount_html(label):
    """'총 350억원 이내' → <b>350억원</b><small>총 · 이내</small>: the figure first, wording kept."""
    found = re.search(r'[\d,]+(?:\.\d+)?\s*(?:조\s*)?(?:[\d,]+\s*)?억\s*원', label or '')
    if not found:
        return h(label or '')
    rest = (label[:found.start()] + ' ' + label[found.end():]).strip()
    rest = re.sub(r'\s+', ' ', rest)
    return f'<b>{h(found[0].replace(" ", ""))}</b>' + (f'<small>{h(rest)}</small>' if rest else '')


def board_table(programs, amount, mark_html):
    """A sortable row per program. `amount(p)` returns the list amount already shown in rows."""
    head = ''.join(
        f'<th scope="col"><button type="button" data-sort-key="{i}"{" data-numeric" if numeric else ""}>{label}</button></th>'
        for i, (label, numeric) in enumerate((('출자사업', False), ('상태', False), ('공고', True), ('마감', True),
                                              ('결과', True), ('출자 예정액', True), ('결성 목표', True),
                                              ('선정', True), ('선정 운용사', False))))
    rows = []
    for p in programs:
        status = p['display_status']
        announced, deadline, result = announced_day(p), _day(p.get('deadline')), result_day(p)
        money = amount(p)
        target = p.get('fund_target_label') or ''
        selected = p.get('selected_gps') or []
        planned = p.get('manager_count_label') or ''
        reported = p.get('reported_result') if not selected else None
        if selected:
            tracks = p.get('gp_tracks') or {}
            names = ''.join(
                f'<li><a href="selected-gp-{h(g["page_key"])}.html">{h(g["name"])}</a>'
                + (f'<small>{h(tracks[g["name"]])}</small>' if tracks.get(g['name']) else '') + '</li>'
                for g in selected)
            gps = f'<ul class="board-gps">{names}</ul>'
            count = f'{len(selected)}곳' + (f'<small>예정 {h(planned)}</small>' if planned else '')
            count_sort = len(selected)
        elif reported and reported.get('managers'):
            names = ''.join(f'<li>{h(name)}</li>' for name in reported['managers'])
            gps = f'<ul class="board-gps reported">{names}</ul><small class="board-reported">보도 기준</small>'
            count = f'{len(reported["managers"])}곳<small>보도 기준</small>'
            count_sort = len(reported['managers'])
        else:
            result_urls = [e['url'] for e in p['events'] if e['type'] in ('선정 결과', '최종 선정')]
            if status == '선정 없음':
                gps = '<span class="board-none">선정 없음</span>'
            elif result_urls:
                # The official result exists but its roster is not yet structured: point to it.
                gps = f'<a class="board-source" href="{h(result_urls[-1])}" target="_blank" rel="noopener">결과 원문 ↗</a>'
            else:
                gps = ''
            count = h(planned) + ('<small>예정</small>' if planned else '')
            count_sort = 0
        scope = ('<small class="board-scope">PE·VC 공동</small>' if p.get('mixed_scope')
                 else '<small class="board-scope">크레딧</small>' if p.get('credit_scope') else '')
        title = (f'<div class="board-program">{mark_html(p["institution_id"], p["institution_name"])}'
                 f'<div><a class="board-institution" href="institution-{h(p["institution_id"])}.html">{h(p["institution_name"])}</a>'
                 f'<a class="board-title" href="program-{h(p["id"])}.html">{h(p["list_title"])}</a>{scope}</div></div>')
        rows.append(
            f'<tr class="board-row" data-phase="{phase(status)}" data-status="{h(status)}" '
            f'data-institution="{h(p["institution_id"])}" data-search="{h(p["title"] + " " + p["list_title"] + " " + p["institution_name"] + " " + " ".join(g["name"] for g in selected))}">'
            + _cell(title, p['list_title'], cls='board-first')
            + _cell(f'<span class="board-status {phase(status)}">{h(status)}</span>', status, '상태')
            + _cell(_dot(announced), announced, '공고')
            + _cell(_dot(deadline), deadline, '마감')
            + _cell(_dot(result), result, '결과')
            + _cell(_amount_html(money), _won(money), '출자 예정액', 'board-num')
            + _cell(_amount_html(target), _won(target), '결성 목표', 'board-num')
            + _cell(count, count_sort, '선정', 'board-num')
            + _cell(gps, ' '.join(g['name'] for g in selected), '선정 운용사')
            + '</tr>')
    return (f'<div class="board-wrap" hidden><table class="board-table"><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def _eok(krw):
    value = krw / 100000000
    return f'{value:,.0f}억원' if value == int(value) else f'{value:,.1f}억원'


def gp_commitment_label(p, name):
    """Planned commitment that applies to one selected GP, from the recruitment notice.

    Per-fund amounts are shown as stated; otherwise the GP's league total and
    team count. A per-GP figure is never derived by division.
    """
    track = re.sub(r'\s|리그$', '', (p.get('gp_tracks') or {}).get(name, ''))
    segments = p.get('segments') if isinstance(p.get('segments'), list) else []
    seg = next((x for x in segments if re.sub(r'\s|리그$', '', x.get('name', '')) == track), None)
    if seg is None and len(segments) == 1:
        seg = segments[0]
    if seg and seg.get('per_fund_amount_krw'):
        return '펀드당 ' + _eok(seg['per_fund_amount_krw'])
    if seg and seg.get('per_fund_max_krw'):
        return '펀드당 ' + _eok(seg['per_fund_max_krw']) + ' 이내'
    if not segments and p.get('per_fund_amount_krw'):
        return '펀드당 ' + _eok(p['per_fund_amount_krw'])
    if seg and seg.get('amount_krw') and seg.get('manager_count'):
        return f"{seg.get('name')} {_eok(seg['amount_krw'])} · {seg['manager_count']}곳" if len(segments) > 1 else f"{_eok(seg['amount_krw'])} · {seg['manager_count']}곳"
    return ''


def gp_history_table(merged, mark_html):
    """One row per official selection: 출자기관 · 출자사업 · 리그 · 공고 · 결과 · 근거."""
    rows = []
    for p, g in merged:
        track = (p.get('gp_tracks') or {}).get(g['name'], '')
        rows.append(
            '<tr>'
            f'<td class="gp-hist-program"><div class="board-program">{mark_html(p["institution_id"], p["institution_name"])}'
            f'<div><a class="board-institution" href="institution-{h(p["institution_id"])}.html">{h(p["institution_name"])}</a>'
            f'<a class="board-title" href="program-{h(p["id"])}.html">{h(p["list_title"])}</a></div></div></td>'
            f'<td data-label="리그">{h(track)}</td>'
            f'<td data-label="출자 예정" class="board-num">{h(gp_commitment_label(p, g["name"]))}</td>'
            f'<td data-label="공고">{_dot(announced_day(p))}</td>'
            f'<td data-label="결과">{_dot(result_day(p))}</td>'
            f'<td data-label="근거"><a class="board-source" href="{h(g["source_url"])}" target="_blank" rel="noopener">선정 원문 ↗</a></td>'
            '</tr>')
    return ('<table class="gp-history"><thead><tr><th>출자사업</th><th>리그</th><th>출자 예정</th><th>공고</th><th>결과</th><th>근거</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def phase_tabs(programs):
    counts = defaultdict(int)
    for p in programs:
        counts[phase(p['display_status'])] += 1
    counts['all'] = len(programs)
    return ('<div class="board-phases" role="tablist" aria-label="진행 단계">'
            + ''.join(f'<button type="button" role="tab" data-phase="{key}" aria-selected="{"true" if key == "all" else "false"}">'
                      f'{label} <span>{counts[key]}</span></button>' for key, label in PHASES)
            + '</div><div class="board-views" role="group" aria-label="보기 방식">'
              '<button type="button" data-view="list" aria-pressed="true">목록</button>'
              '<button type="button" data-view="table" aria-pressed="false">표</button></div>')


BOARD_SCRIPT = '''<script>(function(){const q=document.querySelector('.controls input'),inst=document.querySelector('.controls select');let ph='all';const wrap=document.querySelector('.board-wrap'),lists=document.querySelectorAll('.program-section');
function setView(v){const t=v==='table';wrap.hidden=!t;lists.forEach(e=>e.classList.toggle('board-off',t));document.querySelectorAll('[data-view]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.view===v)));try{localStorage.setItem('lp-view',v)}catch(e){}}
function match(r){return (r.textContent+' '+(r.dataset.search||'')).toLowerCase().includes(q.value.toLowerCase())&&(!inst.value||r.dataset.institution===inst.value)&&(ph==='all'||r.dataset.phase===ph)}
function run(){let n=0;document.querySelectorAll('.program').forEach(r=>{r.hidden=!match(r);if(!r.hidden)n++});document.querySelectorAll('.program-section').forEach(sec=>{const k=sec.querySelectorAll('.program:not([hidden])').length;sec.hidden=k===0;sec.querySelector('.section-title span').textContent=k});document.querySelectorAll('.board-row').forEach(r=>{r.hidden=!match(r)});document.querySelector('#count').textContent=n+'개 사업';document.querySelector('#empty').hidden=n!==0}
const u=new URLSearchParams(location.search);if(u.get('q'))q.value=u.get('q');if(u.get('inst'))inst.value=u.get('inst');if(u.get('phase'))ph=u.get('phase');document.querySelectorAll('[role=tab]').forEach(x=>x.setAttribute('aria-selected',String(x.dataset.phase===ph)));
function save(){const n=new URLSearchParams();if(q.value)n.set('q',q.value);if(inst.value)n.set('inst',inst.value);if(ph!=='all')n.set('phase',ph);const v=document.querySelector('[data-view][aria-pressed=true]');if(v&&!wrap.hidden)n.set('view','table');history.replaceState(null,'',location.pathname+(n.toString()?'?'+n:''))}
q.addEventListener('input',()=>{run();save()});inst.addEventListener('change',()=>{run();save()});
document.querySelectorAll('[data-phase][role=tab]').forEach(b=>b.addEventListener('click',()=>{ph=b.dataset.phase;document.querySelectorAll('[role=tab]').forEach(x=>x.setAttribute('aria-selected',String(x===b)));run();save()}));
document.querySelectorAll('[data-view]').forEach(b=>b.addEventListener('click',()=>{setView(b.dataset.view);save()}));
let dir={};document.querySelectorAll('[data-sort-key]').forEach(b=>b.addEventListener('click',()=>{const i=+b.dataset.sortKey,num=b.hasAttribute('data-numeric'),body=document.querySelector('.board-table tbody');dir[i]=dir[i]===-1?1:-1;const rows=[...body.rows];rows.sort((a,c)=>{let x=a.cells[i].dataset.sort||'',y=c.cells[i].dataset.sort||'';if(!x&&y)return 1;if(x&&!y)return -1;if(num&&!/-/.test(x+y)){x=+x;y=+y}return (x<y?-1:x>y?1:0)*dir[i]});rows.forEach(r=>body.appendChild(r));document.querySelectorAll('[data-sort-key]').forEach(x=>x.removeAttribute('aria-sort'));b.setAttribute('aria-sort',dir[i]===1?'ascending':'descending')}));
let v=u.get('view')||null;if(!v){try{v=localStorage.getItem('lp-view')}catch(e){}}if(window.matchMedia('(max-width:600px)').matches){wrap.hidden=true;lists.forEach(e=>e.classList.remove('board-off'))}else{setView(v||(window.matchMedia('(min-width:900px)').matches?'table':'list'))}run()})();</script>'''


def gp_matrix(groups, as_of):
    """Rows: GPs with an official selection. Columns: LPs. Cells: the selecting programs by year.

    `groups` is a list of (display_gp, [(program, gp), ...]) already merged by GP identity.
    """
    institutions = defaultdict(int)
    for _, entries in groups:
        for p, _ in entries:
            institutions[(p['institution_id'], p['institution_name'])] += 1
    columns = sorted(institutions, key=lambda k: (-institutions[k], k[1]))
    years = sorted({announced_day(p)[:4] for _, entries in groups for p, _ in entries if announced_day(p)}, reverse=True)
    head = '<th scope="col" class="matrix-gp">운용사</th><th scope="col" class="matrix-total">합계</th>' + ''.join(
        f'<th scope="col"><a href="institution-{h(key)}.html">{h(name)}</a></th>' for key, name in columns)
    rows = []
    ordered = sorted(groups, key=lambda item: (-len({p['id'] for p, _ in item[1]}), item[0]['name']))
    for gp, entries in ordered:
        by_lp = defaultdict(dict)
        amounts = {}
        for p, g in entries:
            by_lp[(p['institution_id'], p['institution_name'])][p['id']] = p
            amounts[p['id']] = gp_commitment_label(p, g['name'])
        cells = ''
        for column in columns:
            links = ''.join(
                f'<a data-year="{h(announced_day(p)[:4])}" href="program-{h(p["id"])}.html" title="{h(p["list_title"] + (" · " + amounts[p["id"]] if amounts[p["id"]] else ""))}">'
                f'{h(announced_day(p)[2:4] or "–")}</a>'
                for p in sorted(by_lp.get(column, {}).values(), key=announced_day, reverse=True))
            cells += f'<td>{links}</td>'
        total = len({p['id'] for p, _ in entries})
        search = gp['name'] + ' ' + ' '.join(name for _, name in by_lp)
        rows.append(f'<tr data-search="{h(search)}"><th scope="row" class="matrix-gp"><a href="selected-gp-{h(gp["page_key"])}.html">{h(gp["name"])}</a></th>'
                    f'<td class="matrix-total">{total}</td>{cells}</tr>')
    chips = ''.join(f'<button type="button" data-year="{h(y)}" aria-pressed="false">{h(y)}</button>' for y in years)
    body = (f'<header class="list-header"><p class="result-summary">공식 선정 운용사 <span id="count">{len(groups)}</span>곳 · 출자기관 {len(columns)}곳</p></header>'
            '<div class="controls"><input aria-label="운용사·기관 검색" placeholder="운용사·기관 검색"></div>'
            f'<div class="board-phases matrix-years" aria-label="모집 공고 연도"><button type="button" data-year="" aria-pressed="true">전체</button>{chips}</div>'
            '<p class="matrix-note">칸의 숫자는 선정된 출자사업의 모집 공고 연도입니다. 누르면 해당 사업으로 이동합니다. 공식 선정 결과만 셉니다.</p>'
            f'<div class="matrix-wrap"><table class="matrix-table"><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            '<p id="empty" hidden>조건에 맞는 운용사가 없습니다.</p>'
            '''<script>(function(){const q=document.querySelector('.controls input');let y='';
function run(){let n=0;document.querySelectorAll('.matrix-table tbody tr').forEach(r=>{let t=0;r.querySelectorAll('td a[data-year]').forEach(a=>{const on=!y||a.dataset.year===y;a.hidden=!on;if(on)t++});const ids=new Set([...r.querySelectorAll('td a[data-year]:not([hidden])')].map(a=>a.getAttribute('href')));r.querySelector('.matrix-total').textContent=ids.size;r.hidden=!(ids.size&&r.dataset.search.toLowerCase().includes(q.value.toLowerCase()));if(!r.hidden)n++});document.querySelector('#count').textContent=n;document.querySelector('#empty').hidden=n!==0}
q.addEventListener('input',run);document.querySelectorAll('.matrix-years button').forEach(b=>b.addEventListener('click',()=>{y=b.dataset.year;document.querySelectorAll('.matrix-years button').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));run()}))})();</script>''')
    return body


BOARD_CSS = '''
.lp-sample .index-controls{grid-template-columns:minmax(0,1fr) 200px}
.lp-sample .board-bar{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:-4px 0 12px}
.lp-sample .board-phases,.lp-sample .board-views{display:flex;gap:6px;flex-shrink:0}
.lp-sample .board-bar .board-phases{overflow-x:auto;scrollbar-width:none;flex-shrink:1;min-width:0}.lp-sample .board-bar .board-phases::-webkit-scrollbar{display:none}
.lp-sample .board-phases button,.lp-sample .board-views button{white-space:nowrap}
.lp-sample .board-phases button,.lp-sample .board-views button{font:inherit;font-size:13px;font-weight:600;border:1px solid var(--separator);background:#fff;color:var(--secondary);border-radius:999px;padding:5px 12px;cursor:pointer}
.lp-sample .board-phases button span{color:var(--tertiary);font-weight:600;margin-left:2px}
.lp-sample .board-phases [aria-selected=true],.lp-sample .board-phases [aria-pressed=true],.lp-sample .board-views [aria-pressed=true]{background:var(--text);border-color:var(--text);color:#fff}
.lp-sample .board-phases [aria-selected=true] span,.lp-sample .board-phases [aria-pressed=true] span{color:#d4d4d4}
.lp-sample .board-off{display:none}
.lp-sample .board-wrap,.lp-sample .matrix-wrap{overflow:auto;border-top:1px solid var(--separator);max-height:calc(100vh - 190px);margin-bottom:24px}
.lp-sample .board-wrap{width:min(1320px,calc(100vw - 32px));margin-left:calc(50% - min(660px,50vw - 16px))}
.lp-sample table.board-table,.lp-sample table.matrix-table{table-layout:auto;border-collapse:separate;border-spacing:0}
.lp-sample table.board-table{min-width:1180px;width:100%}.lp-sample table.matrix-table{width:auto;min-width:0}
.lp-sample .board-table td[data-label="출자 예정액"],.lp-sample .board-table td[data-label="결성 목표"]{white-space:normal;min-width:96px;max-width:170px}
.lp-sample .board-table th,.lp-sample .matrix-table thead th{position:sticky;top:0;z-index:2;background:#fff;font-size:12px;font-weight:600;color:var(--secondary);padding:10px 8px;border-bottom:1px solid var(--strong-border,#d4d4d4);white-space:nowrap}
.lp-sample .board-table th button{all:unset;cursor:pointer}.lp-sample .board-table th button:after{content:" ↕";color:var(--tertiary)}
.lp-sample .board-table th[aria-sort] button:after,.lp-sample .board-table button[aria-sort]:after{content:""}
.lp-sample .board-table td,.lp-sample .matrix-table td,.lp-sample .matrix-table tbody th{font-size:13px;padding:10px 8px;border-bottom:1px solid var(--separator);vertical-align:top;white-space:nowrap}
.lp-sample .board-table td small,.lp-sample .board-table td .board-scope{display:block;font-size:11px;color:var(--tertiary)}
.lp-sample .board-first{position:sticky;left:0;z-index:1;background:#fff;min-width:280px;max-width:340px;white-space:normal!important}
.lp-sample .board-table thead th:first-child,.lp-sample .matrix-table thead th:first-child{left:0;z-index:3}
.lp-sample .board-program{display:grid;grid-template-columns:28px minmax(0,1fr);gap:8px}
.lp-sample .board-program .lp-mark{width:28px;height:28px;font-size:9px}
.lp-sample .board-institution{display:block;font-size:11.5px;color:var(--secondary);text-decoration:none}
.lp-sample .board-title{display:block;font-weight:600;font-size:13.5px;line-height:1.38;text-decoration:none;color:var(--text)}
.lp-sample .board-title:hover,.lp-sample .board-gps a:hover,.lp-sample .matrix-table a:hover{text-decoration:underline}
.lp-sample .board-status{font-size:12px;font-weight:600;color:var(--secondary)}.lp-sample .board-status:before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;margin-right:6px;vertical-align:2px;background:#c8c8cc}
.lp-sample .board-status.open{color:#c4322a}.lp-sample .board-status.open:before{background:#c4322a}.lp-sample .board-status.review:before{background:#d08a1a}.lp-sample .board-status.done:before{background:#2f7d4f}
.lp-sample .board-num b{font-weight:600}.lp-sample .board-num small{white-space:normal}
.lp-sample .board-num{text-align:right;font-variant-numeric:tabular-nums}
.lp-sample .board-gps{list-style:none;margin:0;padding:0;white-space:normal;min-width:180px}.lp-sample .board-gps li{line-height:1.45}
.lp-sample .board-gps a{text-decoration:none;color:var(--text)}.lp-sample .board-gps small{display:inline!important;margin-left:4px}
.lp-sample .board-gps.reported li{color:var(--secondary)}
.lp-sample .board-source{font-size:12.5px;color:var(--secondary);text-decoration:none}.lp-sample .board-source:hover{text-decoration:underline}.lp-sample .board-none{font-size:12.5px;color:var(--secondary)}
.lp-sample .matrix-gp{position:sticky;left:0;z-index:1;background:#fff;text-align:left!important;min-width:170px}.lp-sample .matrix-table thead th:not(.matrix-gp){min-width:64px;max-width:96px;white-space:normal;word-break:keep-all;line-height:1.3}
.lp-sample .matrix-table thead th{text-align:center}.lp-sample .matrix-table thead th a{text-decoration:none;color:var(--secondary)}
.lp-sample .matrix-table tbody th a{text-decoration:none;font-weight:600;color:var(--text)}
.lp-sample .matrix-table td{text-align:center}.lp-sample .matrix-table td a{display:inline-block;min-width:24px;margin:1px;padding:1px 4px;border-radius:4px;background:var(--surface-muted,#f7f7f8);font-size:12px;font-weight:600;text-decoration:none;color:var(--text)}
.lp-sample .matrix-total{font-weight:700;text-align:center}
.lp-sample .matrix-note{font-size:12px;color:var(--secondary);margin:10px 0}
.lp-sample .matrix-years{margin:0 0 4px}
@media(max-width:600px){.lp-sample .board-views{display:none}.lp-sample .board-phases button{padding:5px 10px;font-size:12.5px}.lp-sample .index-controls{grid-template-columns:minmax(0,1fr) 128px}.lp-sample .index-controls input{grid-column:auto}.lp-sample .board-first{min-width:200px;max-width:220px}.lp-sample .board-wrap,.lp-sample .matrix-wrap{max-height:none;width:100vw;margin-left:-14px}.lp-sample table.board-table{min-width:980px}}
'''
