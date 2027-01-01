"""Put the reviewed build supplement on a stored LP state before the site is built.

The stored state lacks some values the published site shows: a reviewed value whose save path is not
there yet, or a past program imported once from a pinned bundle. `data/lp_build_supplement.json` lists
each of them with its source and the reason it is not stored yet (`class`, `until`). Every build puts
them on a copy of the stored state; the operating store is never written.

Rules (decided 2026-12-31):

* A field is filled only when the stored value is empty ('' and a missing cell alike) or is exactly the
  value it had when the entry was written (`stored_value`). `only_if_stored` fills on that exact text only.
* When the store already shows the same thing, nothing happens and the entry is reported as stored.
  For sources, managers, events and stages only what a reader sees is compared (names, quotes, dates,
  stage labels, amounts). Such a line stays in the file (class 가, 2027-01-02). Do not remove it: it is
  the only record of that value outside the store, so if the store loses the value, the build still
  puts the reviewed one on, as the notes copy does.
* Any other stored value is a conflict: a newer collection said something else. The build stops and
  names both values. Nothing is written.
* A joint KDB amount must be the program's own stored joint total (funding_plan), never a share.
* A program is added once. A withdrawn program, or another id holding the same notice (the screen
  address would change), stops the build.
* When the store holds the same program (same id, or same institution and notice address) the store is
  used and the supplement line steps back (decided 2027-01-01): reported under `yielded` with the
  differences no reader sees (source quotes, the check time). Any other difference (name, amounts,
  segments, fund size, deadline, managers, notice dates, summary, stages...) stops the build and shows
  both values: which is right is not guessed.
  The line stays in the file, so it comes back by itself if a later store loses the program.
* `screen_hide` takes a value off the build copy only; a value other than the expected one stops.
* Newer notices (2027-01-01, the same rule as the stored reviews): when a recruitment or correction
  notice was attached to a program after the day the supplement was reviewed against (the base run's
  store, 2026-12-29), each of its fields is looked at. A stored value whose recorded source (the
  extraction evidence's address, and deadline_source_url for a deadline) is that notice, and that
  shows something else, is kept and the supplement field is not put on. A value not read from the
  notice follows the rules above (filled, or a stop). Either way one line (program, field, old value,
  new value) goes to data['review_notices'], and the site's check (render_published_state.review_lines)
  counts it as a blocking line: no formal build passes it without approval. No newer notice, no line.
  A field where the attached notice was read over the board summary is no newer notice and still wins.
* Groups (2027-01-01, lp_fact_guard's amount and schedule groups, with the manager count and the amount
  words in the amount group): once one field of a group takes a newer notice's value, no supplement
  field of that group is put on, and each is written. For the amount group, a stored league list or
  per-fund amount not read from the newer notice that does not add up to the new total is emptied and
  written, so an old misread amount cannot come back. Other groups keep their supplement.
* This file is public and must pass `lp_public_guard`: a source on a site the project does not quote
  keeps its address and the SHA-256 of the quoted text (`quote_sha256`), never the text. Values are
  compared with every quote turned into that fingerprint, so a stored value that still holds the
  text counts as the same.

    python services/lp/src/lp_build_supplement.py check STATE.json
    python services/lp/src/lp_build_supplement.py apply STATE.json OUT.json [REPORT.json]

STATE is the stored-state file the site build reads ({'data': {...}}). Exit 2 means: do not build.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sys
from pathlib import Path

try:
    from . import lp_public_guard as guard
except ImportError:
    import lp_public_guard as guard

ENTRIES = Path(__file__).resolve().parents[3] / 'data' / 'lp_build_supplement.json'
EMPTY = (None, '', [], {})
CLASSES = {'가', '나', '다', '결정 대기'}
VISIBLE = {'name', 'quote_sha256', 'title', 'date', 'date_label', 'label', 'type', 'detail', 'status'}
PROJECTED = {'extraction_evidence', 'selected_gps', 'events', 'schedule_stages'}
# The only differences a store copy may have and still take over from a supplement line: fields no
# reader sees (source quotes, when it was checked). Any other field is on the program page (segments,
# fund size, selected managers, notice dates, summary, stages...), so a difference there stops.
UNSEEN = ('review_evidence', 'extraction_evidence', 'checked_at')

# The base run the supplement was reviewed against, and that store's day.
REVIEWED_THROUGH = {'3aab319fce7853db093a3c9c': '2026-12-29'}
NEWER_TYPES = {'모집 공고', '최초 모집 공고', '재공고', '공동 모집', '변경 공고', '정정 공고'}
CORRECTION_TYPES = {'재공고', '변경 공고', '정정 공고'}
NEWER_TITLE = re.compile(r'정정|변경|연장|재공고|재모집|추가\s*모집')


def _kind(event):
    """A notice type without spaces: '정정공고' and '정정 공고' are the same type (2027-01-01)."""
    return re.sub(r'\s+', '', str(event.get('type') or ''))


_TYPES = {t.replace(' ', '') for t in NEWER_TYPES}
_CORRECTIONS = {t.replace(' ', '') for t in CORRECTION_TYPES}
AMOUNT = ('total', 'commitment', 'amount', '출자규모')
SOURCES = {'commitment_amount_krw': AMOUNT, 'commitment_label': AMOUNT, 'list_commitment_label': AMOUNT,
           'deadline': ('deadline', 'deadline_day', 'deadline_time', '접수 마감'),
           'manager_count_label': ('manager_count', '선정 수'), 'fund_target_label': ('fund_target',),
           'per_fund_amount_krw': ('per_fund',), 'per_fund_qualifier': ('per_fund',),
           'segments': ('pe_segments', 'allocation', 'pe_allocation')}


# Fields that must agree with each other: lp_fact_guard.GROUPS' amount and schedule groups, with the
# manager count and the amount words added to the amount group.
GROUPS = {
    'amount': ('commitment_amount_krw', 'total_commitment_amount_krw', 'per_fund_amount_krw', 'per_fund_qualifier',
               'commitment_label', 'list_commitment_label', 'segments', 'funding_plan', 'manager_count',
               'manager_count_label'),
    'schedule': ('deadline', 'deadline_precision', 'schedule_stages'),
}


def group_of(field):
    return next((g for g, fields in GROUPS.items() if field in fields), None)


def stale_amounts(program, later):
    """After a new total: stored leagues or per-fund amount not read from the newer notice that do not add up to it."""
    total, urls, out = program.get('commitment_amount_krw'), {e.get('url') for e in later}, []
    segments = program.get('segments') or []
    if segments and not read_sources(program, 'segments') & urls:
        amounts = [s.get('amount_krw') for s in segments if isinstance(s, dict)]
        if not all(isinstance(a, int) for a in amounts) or sum(amounts) != total:
            out.append('segments')
    per_fund, count = program.get('per_fund_amount_krw'), program.get('manager_count')
    if per_fund not in EMPTY and not read_sources(program, 'per_fund_amount_krw') & urls:
        if not (isinstance(count, int) and isinstance(total, int) and per_fund * count == total):
            out.append('per_fund_amount_krw')
    return out


def newer_notices(program, cutoff):
    # lp_review_guard.newer_notices와 같은 판정(같은 표본 SAMPLES로 시험): 종류가 모집·정정 글이어야 하고
    # (결과 글은 제목에 [재공고]가 있어도 아님), 기준일 뒤면 새 글, 기준일 당일이면 정정 종류나 정정어 제목일 때만.
    def newer(e):
        kind = _kind(e)
        if kind not in _TYPES:
            return False
        day = str(e.get('date') or '')
        corrected = kind in _CORRECTIONS or bool(NEWER_TITLE.search(e.get('title') or ''))
        return day > cutoff or day == cutoff and corrected
    return [e for e in program.get('events') or [] if newer(e)]


def read_sources(program, field):
    """Where the store read this field's value (the evidence's addresses)."""
    found = {program['deadline_source_url']} if field == 'deadline' and program.get('deadline_source_url') else set()
    evidence = program.get('extraction_evidence') or {}
    for key in SOURCES.get(field, ()):
        items = evidence.get(key) or []
        for item in items if isinstance(items, list) else [items]:
            if isinstance(item, dict) and item.get('source_url'):
                found.add(item['source_url'])
    return found


def _short(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)[:200] if not isinstance(value, str) else value[:200]


class Stop(Exception):
    """Do not build."""


def fingerprint(value):
    """`value` with every quote turned into the SHA-256 of its text."""
    if isinstance(value, dict):
        out = {k: fingerprint(v) for k, v in value.items() if k != 'quote'}
        if isinstance(value.get('quote'), str):
            out['quote_sha256'] = hashlib.sha256(value['quote'].encode('utf-8')).hexdigest()
        return out
    if isinstance(value, list):
        return [fingerprint(v) for v in value]
    return value


def visible(field, value):
    """What a reader sees of `value` (only for sources, managers, events and stages)."""
    if field not in PROJECTED:
        return value

    def walk(v):
        if isinstance(v, dict):
            return {k: walk(x) for k, x in sorted(v.items())
                    if x != '' and (k in VISIBLE or k.endswith('_krw') or isinstance(x, (dict, list)) and k != 'cells')}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v
    return walk(value)


def verdict(entry, current):
    """'stored' (the store already shows it), 'apply' or 'stop'."""
    if current == entry['value'] or current not in EMPTY and fingerprint(current) == fingerprint(entry['value']):
        return 'stored'
    if current not in EMPTY and visible(entry['field'], fingerprint(current)) == visible(entry['field'], fingerprint(entry['value'])):
        return 'stored'
    old = fingerprint(current) == fingerprint(entry['stored_value'])
    if entry.get('only_if_stored'):
        return 'apply' if old else 'stop'
    return 'apply' if current in EMPTY or old else 'stop'


def _sourced(evidence):
    items = evidence if isinstance(evidence, list) else (evidence or {}).get('evidence', [evidence])
    return bool(items) and all(isinstance(e, dict) and str(e.get('source_url') or e.get('url') or '').startswith('https://')
                               for e in items)


def load(path=ENTRIES):
    """The reviewed supplement; refuses an entry without class, reason, source, or with personal data."""
    supplement = json.loads(Path(path).read_text(encoding='utf-8'))
    found = guard.problems(supplement)
    if found:
        kind, where = found[0]
        raise ValueError(f'Build supplement holds a {kind} at {where} ({len(found)} in all)')
    for entry in supplement['fields'] + supplement['programs'] + supplement.get('screen_hide', []):
        if entry.get('class') not in CLASSES or not str(entry.get('until') or '').strip():
            raise ValueError('Build supplement entry without class or reason')
    for entry in supplement['fields']:
        if not _sourced(entry.get('evidence')) or not {'program_id', 'field', 'value', 'stored_value'} <= set(entry):
            raise ValueError(f"Build supplement field without source: {entry.get('program_id')} {entry.get('field')}")
    for entry in supplement['programs']:
        if not _sourced(entry) or not entry['program'].get('id'):
            raise ValueError('Build supplement program without source')
    return supplement


def _urls(program):
    return {e.get('url') for e in program.get('events') or [] if e.get('url')}


def _yield_or_stop(stored, program):
    """The store holds this program: the fields no reader sees that differ, or Stop naming both values."""
    def value(p, k):
        v = p.get(k)
        return None if v in EMPTY else v
    differ = sorted(k for k in set(stored) | set(program) if value(stored, k) != value(program, k))
    shown = [k for k in differ if k not in UNSEEN]
    if shown:
        both = '; '.join(f"{k}: store {json.dumps(value(stored, k), ensure_ascii=False)[:160]} / supplement "
                         f"{json.dumps(value(program, k), ensure_ascii=False)[:160]}" for k in shown)
        raise Stop(f"the store holds {program['id']} with other shown values, which is right is not decided here: {both}")
    return differ


def apply(state, supplement):
    """(new state, report). Raises Stop on any conflict; `state` itself is never changed."""
    state = copy.deepcopy(state)
    programs = state['data']['programs']
    by_id = {p['id']: p for p in programs}
    withdrawn = set(state['data'].get('program_withdrawals') or {})
    report = {'applied': [], 'stored': [], 'added': [], 'added_stored': [], 'yielded': [], 'hidden': [], 'hidden_absent': [],
              'newer': []}
    cutoff = supplement.get('reviewed_through') or REVIEWED_THROUGH.get(supplement.get('base_run'))
    if not cutoff:
        raise Stop(f"the day the supplement was reviewed against is not known: {supplement.get('base_run')}")
    notes = state['data'].setdefault('review_notices', [])
    # First the groups a newer notice's value moved: their other supplement fields are not put on.
    moved = {}
    for entry in supplement['fields']:
        program = by_id.get(entry['program_id'])
        if program is None or not group_of(entry['field']):
            continue
        later, current = newer_notices(program, cutoff), program.get(entry['field'])
        if (later and current not in EMPTY and read_sources(program, entry['field']) & {e.get('url') for e in later}
                and visible(entry['field'], current) != visible(entry['field'], entry['value'])):
            moved.setdefault((entry['program_id'], group_of(entry['field'])), later)
    for entry in supplement['fields']:
        pid, field = entry['program_id'], entry['field']
        program = by_id.get(pid)
        if program is None:
            raise Stop(f'no program to put it on: {pid}')
        current = program.get(field)
        later = newer_notices(program, cutoff)
        if (pid, group_of(field)) in moved and not (
                read_sources(program, field) & {e.get('url') for e in later} and current not in EMPTY):
            tag = f'보완 검토({cutoff}) 뒤 새 글({later[-1].get("date")})'
            note = {'program': pid, 'field': field, 'old': _short(entry['value']),
                    'new': _short(current) if current not in EMPTY else '',
                    'why': f'{tag}로 같은 묶음({group_of(field)})이 새 값으로 넘어가 보완 값은 입히지 않음'}
            notes.append(note)
            report['newer'].append(note)
            continue
        if later:
            tag = f'보완 검토({cutoff}) 뒤 새 글({later[-1].get("date")})'
            from_new = current not in EMPTY and read_sources(program, field) & {e.get('url') for e in later}
            if from_new and visible(field, current) != visible(field, entry['value']):
                note = {'program': pid, 'field': field, 'old': _short(entry['value']), 'new': _short(current),
                        'why': f'{tag}에서 읽은 값을 보임, 보완 값은 입히지 않음'}
                notes.append(note)
                report['newer'].append(note)
                continue
            if not from_new:
                note = {'program': pid, 'field': field, 'old': _short(entry['value']), 'new': '',
                        'why': f'{tag}에서 값을 못 읽었거나 출처가 새 글이 아니어서 보완 규칙대로 둠'}
                notes.append(note)
                report['newer'].append(note)
        state_of = verdict(entry, current)
        if state_of == 'stored':
            report['stored'].append([pid, field])
            continue
        if state_of == 'stop':
            raise Stop(f'the store says otherwise: {pid} {field} = {json.dumps(current, ensure_ascii=False)[:200]}'
                       f' (supplement: {json.dumps(entry["value"], ensure_ascii=False)[:200]})')
        if entry.get('kind') == 'kdb_joint_total':
            planned = (program.get('funding_plan') or {}).get('planned_joint_commitment_total_krw')
            if planned != entry['value']:
                raise Stop(f'not the stored joint total: {pid} {planned} != {entry["value"]}')
        program[field] = copy.deepcopy(entry['value'])
        report['applied'].append([pid, field])
    # A total moved to a newer notice's value: stale leagues and per-fund amounts are emptied.
    for (pid, group), later in moved.items():
        if group != 'amount':
            continue
        program = by_id[pid]
        for field in stale_amounts(program, later):
            note = {'program': pid, 'field': field, 'old': _short(program[field]), 'new': '',
                    'why': f'새 글({later[-1].get("date")})의 총액 {program.get("commitment_amount_krw")}과 합이 맞지 않고 출처가 새 글이 아니어서 비움'}
            notes.append(note)
            report['newer'].append(note)
            program.pop(field)
    for hide in supplement.get('screen_hide') or []:
        pid, field, key = hide['program_id'], hide['field'], hide['key']
        program = by_id.get(pid)
        if program is None:
            raise Stop(f'no program to put it on: {pid}')
        holder = program.get(field) or {}
        if key not in holder:
            report['hidden_absent'].append([pid, field, key])
            continue
        if holder[key] != hide['expected']:
            raise Stop(f'the value to hide is not the expected one: {pid} {field}.{key} = {holder[key]}')
        program[field] = {k: v for k, v in holder.items() if k != key}
        report['hidden'].append([pid, field, key])
    for add in supplement['programs']:
        program = add['program']
        pid = program['id']
        if pid in withdrawn:
            raise Stop(f'a withdrawn program never comes back: {pid}')
        same = [p['id'] for p in programs if p['id'] != pid and p['institution_id'] == program['institution_id']
                and _urls(p) & _urls(program)]
        if same:
            raise Stop(f'the same notice is stored under another id, the screen address would change: {pid} ~ {same}')
        if pid in by_id:
            unseen = _yield_or_stop(by_id[pid], program)
            report['added_stored'].append(pid)
            report['yielded'].append({'program_id': pid, 'unseen_differences': unseen})
            continue
        programs.append(copy.deepcopy(program))
        by_id[pid] = programs[-1]
        report['added'].append(pid)
    return state, report


def main(argv):
    if len(argv) < 3 or argv[1] not in ('check', 'apply') or (argv[1] == 'apply' and len(argv) < 4):
        raise SystemExit(__doc__)
    state = json.loads(Path(argv[2]).read_text(encoding='utf-8'))
    try:
        out, report = apply(state, load())
    except Stop as stop:
        print(f'::error title=LP build supplement stopped::{stop}')
        return 2
    counts = {k: len(v) for k, v in report.items()}
    print(json.dumps(counts, ensure_ascii=False))
    for pid, field in report['stored']:
        print(f'same as the store, kept (the line stays for when the store loses the value): {pid} {field}')
    for y in report['yielded']:
        print(f"same program in the store, the supplement line steps back and is kept: {y['program_id']}"
              + (f" (differs where no reader sees: {', '.join(y['unseen_differences'])})" if y['unseen_differences'] else ''))
    if argv[1] == 'apply':
        Path(argv[3]).write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
        if len(argv) > 4:
            Path(argv[4]).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
