"""Keep a published program's facts when a new run would make them disappear without a source.

A run re-projects published programs from the originals it can read that day.
When a source is blocked, a rule is missing from the running code, or an
original cannot be read, the new projection can lose a deadline, an amount, an
official result or a selected manager that was published before, without any
reviewed reason. Counting programs does not see this (12/28: 17 programs lost
such facts while the count stayed 130).

The comparison is made per group of facts that must agree with each other:

* ``outcome``: selected managers, result notices, status (a result, its managers and
  the status describe one outcome and are kept or replaced together);
* ``schedule``: the deadline and the announcement/application stages;
* ``amount``: the amounts, their label, segments and funding plan.

A group *loses* a fact when a value becomes empty, a manager drops out or a result
notice drops out. A changed value is not a loss. For a group that loses a fact:

1. a new official original attached to the program in this run that speaks to the
   group (the group's new values cite it, or its title, type or opening text names
   what the group is about: a result, cancellation, failed call, re-announcement,
   extension, correction or change) is the original changing: the new values stand;
2. no new original: the group keeps its previously published values (state
   ``no_source``), listed as '확인 필요';
3. a new original that cannot be judged to speak to the group: the group keeps its
   previous values as well, but is marked ``unclear`` with that original, so a
   reader sees '확인 필요' on the program instead of an unexplained old value.

Only the losing group is put back; other groups keep this run's values. Withdrawn
programs are not compared: a reviewed withdrawal is the one way to take a program
out. A whole program that drops out is caught by the stored-state check, not here.

Each kept group carries the day it was first kept ('since'), carried over from the
previous stored copy, so a program left '확인 필요' for days stands out. Kept groups
are also written on the program itself (``fact_check``) for the screens.
"""
from __future__ import annotations

import copy
import re
from datetime import date

RESULT_TYPES = ('선정 결과', '최종 선정', '우선협상대상자', '1차 심사 결과', '접수 결과')
# Notices that decide who is selected (an applicant count or first screening does not).
SELECTION_TYPES = ('선정 결과', '최종 선정', '우선협상대상자')
REASONS = {
    'no_source': '확인 필요: 직전 공개 값이 새 원문 없이 이번 수집에서 사라져 직전 값을 유지함',
    'unclear': '확인 필요: 새 원문이 붙었으나 사라진 값을 그 원문이 말하는지 판단하지 못해 직전 값을 유지함',
}
REASON = REASONS['no_source']
AMOUNT_FIELDS = ('commitment_amount_krw', 'total_commitment_amount_krw', 'per_fund_amount_krw',
                 'commitment_label', 'segments', 'funding_plan')
GROUPS = {
    'outcome': ('selected_gps', 'status', 'status_as_of'),
    'schedule': ('deadline',),
    'amount': AMOUNT_FIELDS,
}
GROUP_STAGES = {'outcome': ('selection', 'preferred'), 'schedule': ('announcement', 'application', 'deadline')}
# What a new original says it is about, read from its title, type and opening text only:
# attachment bodies repeat boilerplate (선정 취소 기준, 연장 가능 ...) in every call.
GROUP_WORDS = {
    'outcome': re.compile(r'선정\s*결과|최종\s*선정|우선협상|선정\s*취소|취소|유찰|철회|무산|번복|교체|운용사\s*변경'),
    'schedule': re.compile(r'마감|연장|기한|일정|연기|취소|유찰|재공고|재\s*공모|변경|정정'),
    'amount': re.compile(r'정정|변경|금액|규모|감액|증액|취소|유찰'),
}
OPENING_CHARS = 400


def _empty(value):
    return value is None or value == '' or value == [] or value == {}


def _managers(program):
    return {str(g.get('name') if isinstance(g, dict) else g).strip()
            for g in program.get('selected_gps') or [] if (g.get('name') if isinstance(g, dict) else g)}


def _results(program):
    return {(e.get('type'), e.get('url')) for e in program.get('events') or []
            if e.get('type') in RESULT_TYPES and e.get('url')}


def lost_by_group(previous, current):
    """{group: [lost fact names]} for the facts `previous` had and `current` no longer has."""
    lost = {}
    for group, fields in (('schedule', ('deadline',)), ('amount', AMOUNT_FIELDS)):
        names = [f for f in fields if not _empty(previous.get(f)) and _empty(current.get(f))]
        if names:
            lost[group] = names
    outcome = []
    if _managers(previous) - _managers(current):
        outcome.append('selected_gps')
    if _results(previous) - _results(current):
        outcome.append('result_events')
    if outcome:
        lost['outcome'] = outcome
    return lost


def lost_facts(previous, current):
    return [name for names in lost_by_group(previous, current).values() for name in names]


def _urls(program):
    urls = {e.get('url') for e in program.get('events') or [] if e.get('url')}
    urls |= {g.get('source_url') for g in program.get('selected_gps') or [] if isinstance(g, dict) and g.get('source_url')}
    urls |= {s.get('source_url') for s in program.get('schedule_stages') or [] if isinstance(s, dict) and s.get('source_url')}
    return urls


def _cited(program, group):
    """Originals the program's values for `group` cite."""
    if group == 'outcome':
        cited = {g.get('source_url') for g in program.get('selected_gps') or [] if isinstance(g, dict)}
        cited |= {e.get('url') for e in program.get('events') or [] if e.get('type') in SELECTION_TYPES}
    else:
        cited = set()
    cited |= {s.get('source_url') for s in program.get('schedule_stages') or []
              if isinstance(s, dict) and s.get('stage') in GROUP_STAGES.get(group, ())}
    return {url for url in cited if url}


def _speaks(group, url, program, source_text):
    if url in _cited(program, group):
        return True
    said = ' '.join(str(e.get(k) or '') for e in program.get('events') or [] if e.get('url') == url
                    for k in ('type', 'title'))
    said += ' ' + (source_text(url) or '' if source_text else '')
    return bool(GROUP_WORDS[group].search(said))


def _restore(group, previous, program):
    """Put back `group`'s previously published values on `program` (in place)."""
    for field in GROUPS[group]:
        if field in previous:
            program[field] = copy.deepcopy(previous[field])
        else:
            program.pop(field, None)
    if group == 'outcome':
        have = {e.get('url') for e in program.get('events') or []}
        back = [copy.deepcopy(e) for e in previous.get('events') or []
                if e.get('type') in RESULT_TYPES and e.get('url') not in have]
        if back:
            program['events'] = sorted((program.get('events') or []) + back,
                                       key=lambda e: (str(e.get('date') or ''), str(e.get('url') or '')))
    stages = GROUP_STAGES.get(group)
    if stages and (previous.get('schedule_stages') or program.get('schedule_stages')):
        program['schedule_stages'] = sorted(
            [s for s in program.get('schedule_stages') or [] if s.get('stage') not in stages]
            + [copy.deepcopy(s) for s in previous.get('schedule_stages') or [] if s.get('stage') in stages],
            key=lambda s: str(s.get('date') or ''))


def keep_previous(previous_programs, programs, withdrawn=(), previous_kept=(), today=None, source_text=None):
    """Return (programs, kept): a group that would lose facts without a new original speaking to it
    keeps its previously published values.

    `kept` lists {'program_id', 'group', 'lost', 'state', 'reason', 'since'} (+ 'sources' when
    unclear) for the summary and the program holds. `source_text(url)` returns a short text of a
    notice read in this run (title and opening), or ''.
    """
    before = {p['id']: p for p in previous_programs or [] if isinstance(p, dict) and p.get('id')}
    started = {}
    for entry in previous_kept or []:
        if isinstance(entry, dict):
            started.setdefault((entry.get('program_id'), entry.get('group')), entry.get('since'))
            started.setdefault((entry.get('program_id'), None), entry.get('since'))
    withdrawn = set(withdrawn)
    result, kept = [], []
    for program in programs:
        previous = before.get(program['id'])
        lost = lost_by_group(previous, program) if previous and program['id'] not in withdrawn else {}
        if not lost:
            if 'fact_check' in program:
                program = {k: v for k, v in program.items() if k != 'fact_check'}
            result.append(program)
            continue
        new_sources = sorted(_urls(program) - _urls(previous))
        program, checks = copy.deepcopy(program), []
        for group in ('outcome', 'schedule', 'amount'):
            if group not in lost:
                continue
            if any(_speaks(group, url, program, source_text) for url in new_sources):
                continue  # the original changed: taken as read
            state = 'unclear' if new_sources else 'no_source'
            _restore(group, previous, program)
            since = started.get((program['id'], group)) or started.get((program['id'], None)) or today
            entry = {'program_id': program['id'], 'group': group, 'lost': lost[group], 'state': state,
                     'reason': REASONS[state], 'since': since}
            if state == 'unclear':
                entry['sources'] = new_sources
            kept.append(entry)
            checks.append({k: entry[k] for k in ('group', 'lost', 'state', 'since')})
        if checks:
            program['fact_check'] = checks
        else:
            program.pop('fact_check', None)
        result.append(program)
    return result, kept


def notice_text_index(*notice_lists):
    """url -> title and opening text of the notices read in this run (no attachment bodies)."""
    index = {}
    for notices in notice_lists:
        for notice in notices or []:
            if isinstance(notice, dict) and notice.get('url'):
                text = ' '.join(str(notice.get(k) or '') for k in ('title', 'event_type', 'type'))
                text += ' ' + str(notice.get('body') or '')[:OPENING_CHARS]
                index[notice['url']] = (index.get(notice['url'], '') + ' ' + text).strip()
    return index.get


def kept_lines(kept, today):
    """Warning lines for the stored-state check, longest-kept first; from the second day the
    title says how many days the program has stayed '확인 필요'."""
    def days(entry):
        try:
            return (date.fromisoformat(str(today)[:10]) - date.fromisoformat(str(entry.get('since'))[:10])).days + 1
        except ValueError:
            return 1
    lines = []
    for entry in sorted(kept or [], key=lambda k: (-days(k), str(k.get('program_id')), str(k.get('group')))):
        n = days(entry)
        title = f'LP 확인 필요 {n}일째 (직전 값 유지)' if n > 1 else 'LP 확인 필요 (직전 값 유지)'
        note = ' 새 원문 판단 필요' if entry.get('state') == 'unclear' else ''
        lines.append(f"::warning title={title}::{entry.get('program_id')}: {', '.join(entry.get('lost', []))}{note}"
                     + (f" ({entry['since']}부터)" if n > 1 else ''))
    return lines
