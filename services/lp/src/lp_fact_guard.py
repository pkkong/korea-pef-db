"""Keep a published program's facts when a new run would make them disappear.

A run re-projects published programs from the originals it can read that day.
When a source is blocked, a rule is missing from the running code, or an
original cannot be read, the new projection can lose a deadline, an amount, an
official result or a selected manager that was published before, without any
reviewed reason. Counting programs does not see this (12/28: 17 programs lost
such facts while the count stayed 130).

Before storing, each program that was published before is compared with its
new projection. If any of these facts disappears, the program keeps the whole
previously published version (so its status, schedule and result stay
consistent with each other) and is listed as '확인 필요' with the facts that
would have disappeared. A fact that changes value is not a loss and is kept as
newly read; only a value that becomes empty, a manager that drops out, or a
result notice that drops out counts. Withdrawn programs are not compared: a
reviewed withdrawal is the one way to take a program out.
"""
from __future__ import annotations

import copy

VALUE_FIELDS = ('deadline', 'commitment_amount_krw', 'total_commitment_amount_krw', 'per_fund_amount_krw',
                'commitment_label', 'segments', 'funding_plan')
RESULT_TYPES = ('선정 결과', '최종 선정', '우선협상대상자', '1차 심사 결과', '접수 결과')
REASON = '확인 필요: 직전 공개 값이 이번 수집에서 사라져 직전 값을 유지함'


def _empty(value):
    return value is None or value == '' or value == [] or value == {}


def _managers(program):
    return {str(g.get('name') if isinstance(g, dict) else g).strip()
            for g in program.get('selected_gps') or [] if (g.get('name') if isinstance(g, dict) else g)}


def _results(program):
    return {(e.get('type'), e.get('url')) for e in program.get('events') or []
            if e.get('type') in RESULT_TYPES and e.get('url')}


def lost_facts(previous, current):
    """Names of the facts that `previous` had and `current` no longer has."""
    lost = [f for f in VALUE_FIELDS if not _empty(previous.get(f)) and _empty(current.get(f))]
    if _managers(previous) - _managers(current):
        lost.append('selected_gps')
    if _results(previous) - _results(current):
        lost.append('result_events')
    return lost


def keep_previous(previous_programs, programs, withdrawn=()):
    """Return (programs, kept) where a program that would lose facts keeps its previous version.

    `kept` lists {'program_id', 'reason', 'lost'} for the summary and the program holds.
    """
    before = {p['id']: p for p in previous_programs or [] if isinstance(p, dict) and p.get('id')}
    withdrawn = set(withdrawn)
    result, kept = [], []
    for program in programs:
        previous = before.get(program['id'])
        lost = lost_facts(previous, program) if previous and program['id'] not in withdrawn else []
        if lost:
            result.append(copy.deepcopy(previous))
            kept.append({'program_id': program['id'], 'reason': REASON, 'lost': lost})
        else:
            result.append(program)
    return result, kept
