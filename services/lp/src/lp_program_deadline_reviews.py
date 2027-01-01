"""Reviewed submission deadlines read from a program's original notice.

Some notices state the submission date only in a line the notice reader does not parse
(IBK 은행공고 "(제출 일자) 2026.12.28.(월), 10:00 ~ 15:00 까지"), or only in the attached
notice (2025년 1월 21일(화), 14:00). An entry in
`data/lp_program_deadline_reviews.json` names the program and its original, quotes the
line, and gives the deadline. The date and time must both be quoted in that evidence.
A program still shown as '모집 공고' becomes '접수 중'; the build then shows it as
'접수 마감' once the deadline has passed. An entry whose program is not public changes nothing.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

try:
    from . import lp_review_guard as guard
except ImportError:
    import lp_review_guard as guard

ENTRIES = Path(__file__).resolve().parents[3] / 'data' / 'lp_program_deadline_reviews.json'
FIELDS = {'program_id', 'institution_id', 'source_url', 'evidence', 'deadline', 'reviewed_at', 'reviewed_by'}
DEADLINE = re.compile(r'(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):00\+09:00')


def _compact(text):
    return re.sub(r'\s+', '', str(text))


def _valid(entry):
    if not isinstance(entry, dict) or set(entry) != FIELDS:
        return False
    if not all(isinstance(entry[k], str) and entry[k].strip() for k in FIELDS):
        return False
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,199}', entry['program_id']) or not entry['source_url'].startswith('https://'):
        return False
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', entry['reviewed_at']):
        return False
    match = DEADLINE.fullmatch(entry['deadline'])
    if not match:
        return False
    year, month, day, hour, minute = match.groups()
    evidence = _compact(entry['evidence'])
    quoted = (f'{year}.{month}.{day}', f'{year}년{int(month)}월{int(day)}일')
    return any(q in evidence for q in quoted) and f'{hour}:{minute}' in evidence


def load(path=ENTRIES):
    """Reviewed {program_id: entry}; a missing file means none."""
    if not path.exists():
        return {}
    entries = {}
    for entry in json.loads(path.read_text(encoding='utf-8'))['deadline_reviews']:
        if not _valid(entry) or entry['program_id'] in entries:
            raise ValueError('Invalid reviewed program deadline')
        entries[entry['program_id']] = entry
    return entries


def apply(programs, entries, holds=None):
    """Set the reviewed deadline in place; return the ids that changed.

    With a `holds` list (publication), a review that no longer fits its program, or one overtaken by a
    newer notice whose deadline differs, is left off that program and listed (lp_review_guard)."""
    changed = []
    for program in programs:
        entry = entries.get(program['id'])
        if not entry:
            continue
        why = guard.mismatch(program, entry['institution_id'], entry['source_url'])
        if why:
            guard.stop_or_hold(holds, program['id'], f'검토한 마감을 입히지 않음 ({why}, 검토 {entry["reviewed_at"]})',
                               'Reviewed deadline institution differs' if why == 'institution differs'
                               else 'Reviewed deadline original is not one of its notices')
            continue
        if holds is not None:
            side, reason = guard.decide(program, entry['source_url'], entry['reviewed_at'], entry['deadline'],
                                        program.get('deadline'),
                                        guard.sources(program, guard.DEADLINE_EVIDENCE, 'deadline_source_url'),
                                        guard.same_deadline, '마감')
            if reason:
                holds.append(guard.hold(program['id'], reason))
            if side == 'read':
                continue
        program['deadline'] = entry['deadline']
        stages = [s for s in program.get('schedule_stages') or [] if s.get('stage') != 'deadline']
        stages.insert(min(1, len(stages)), {
            'stage': 'deadline', 'label': '접수 마감', 'original_label': '접수 마감', 'status': 'announced_deadline',
            'date': entry['deadline'], 'precision': 'datetime', 'detail': '', 'source_url': entry['source_url'],
            'show_source': True})
        program['schedule_stages'] = stages
        if program.get('status') == '모집 공고':
            program['status'] = '접수 중'
        changed.append(program['id'])
    return changed
