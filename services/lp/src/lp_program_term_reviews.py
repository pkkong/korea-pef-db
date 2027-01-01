"""Reviewed corrections of a program's offering figures (amount, managers, fund size).

The notice reader takes figures from the original's text. Where a reviewer reads the
original and finds a figure taken from the wrong line (e.g. a minimum fund size read
as the per-fund commitment, 과기공 2025 상반기), an entry in
`data/lp_program_term_reviews.json` names the program and its original, quotes the
overview, and gives the figures to show. Every figure shown must be quoted in that
evidence; an entry whose program is not public changes nothing.

A label review (``label_reviews``) restores the original's limit word that a reader left
out of a label ('총 1,500억원' for the original's '총1,500억원이내'). The whole label, its word
included, must be quoted in the evidence, and its number must be the program's amount or
manager count: a label review changes the words around a figure, never the figure.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

try:
    from . import lp_review_guard as guard
except ImportError:
    import lp_review_guard as guard

ENTRIES = Path(__file__).resolve().parents[3] / 'data' / 'lp_program_term_reviews.json'
REQUIRED = {'program_id', 'institution_id', 'source_url', 'evidence', 'reviewed_at', 'reviewed_by', 'fund_target_label'}
# Given together or not at all: the offering total, the manager count and the segments.
OFFERING = {'commitment_label', 'commitment_amount_krw', 'manager_count_label', 'segments'}
SEGMENT_FIELDS = {'name', 'amount_krw', 'manager_count', 'per_fund_amount_krw'}
# Figures a reviewed offering replaces; a per-fund figure left over would contradict it.
REPLACED = ('per_fund_amount_krw', 'per_fund_qualifier', 'per_fund_range_krw', 'list_commitment_label')
NUMBER = re.compile(r'\d{1,3}(?:,\d{3})+|\d+')


def _compact(text):
    return re.sub(r'\s+', '', str(text))


def _eok(krw):
    return f'{krw // 100_000_000:,}억원'


def _valid(entry):
    if not isinstance(entry, dict) or not REQUIRED <= set(entry) or set(entry) - REQUIRED not in (set(), OFFERING):
        return False
    if not all(isinstance(entry[k], str) and entry[k].strip() for k in REQUIRED | ({'commitment_label', 'manager_count_label'} & set(entry))):
        return False
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,199}', entry['program_id']) or not entry['source_url'].startswith('https://'):
        return False
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', entry['reviewed_at']):
        return False
    evidence = _compact(entry['evidence'])
    # Every number in the shown fund size is quoted in the evidence.
    if not all(n in evidence for n in NUMBER.findall(entry['fund_target_label'])):
        return False
    if 'segments' not in entry:
        return True
    amount, segments = entry['commitment_amount_krw'], entry['segments']
    if not isinstance(amount, int) or amount <= 0 or not isinstance(segments, list) or not segments:
        return False
    for segment in segments:
        if (not isinstance(segment, dict) or set(segment) != SEGMENT_FIELDS
                or not all(isinstance(segment[k], str) and segment[k].strip() for k in ('name', 'manager_count'))
                or not all(isinstance(segment[k], int) and segment[k] > 0 for k in ('amount_krw', 'per_fund_amount_krw'))
                or not all(_compact(x) in evidence for x in (_eok(segment['amount_krw']), _eok(segment['per_fund_amount_krw'])))):
            return False
    # The segments add up to the stated total, and the total is quoted.
    return sum(s['amount_krw'] for s in segments) == amount and _compact(_eok(amount)) in evidence


def load(path=ENTRIES):
    """Reviewed {program_id: entry}; a missing file means none."""
    if not path.exists():
        return {}
    entries = {}
    for entry in json.loads(path.read_text(encoding='utf-8'))['term_reviews']:
        if not _valid(entry) or entry['program_id'] in entries:
            raise ValueError('Invalid reviewed program terms')
        entries[entry['program_id']] = entry
    return entries


LABEL_REQUIRED = {'program_id', 'institution_id', 'source_url', 'evidence', 'reviewed_at', 'reviewed_by'}
LABELS = ('commitment_label', 'manager_count_label')


def _number(label):
    """The one number in a label, or None."""
    found = NUMBER.findall(label)
    return int(found[0].replace(',', '')) if len(found) == 1 else None


def _valid_label(entry):
    if not isinstance(entry, dict) or not LABEL_REQUIRED < set(entry) or set(entry) - LABEL_REQUIRED - set(LABELS):
        return False
    if not all(isinstance(entry[k], str) and entry[k].strip() for k in set(entry)):
        return False
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,199}', entry['program_id']) or not entry['source_url'].startswith('https://'):
        return False
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', entry['reviewed_at']):
        return False
    evidence = _compact(entry['evidence'])
    if 'commitment_label' in entry and not re.fullmatch(r'총 [\d,]+억원 이내', entry['commitment_label']):
        return False
    if 'manager_count_label' in entry and not re.fullmatch(r'\d+개(?:사)?(?: 이내)?', entry['manager_count_label']):
        return False
    return all(_compact(entry[k]) in evidence and _number(entry[k]) for k in LABELS if k in entry)


def load_labels(path=ENTRIES):
    """Reviewed {program_id: label entry}; none when the file or its list is missing."""
    if not path.exists():
        return {}
    entries = {}
    for entry in json.loads(path.read_text(encoding='utf-8')).get('label_reviews', []):
        if not _valid_label(entry) or entry['program_id'] in entries:
            raise ValueError('Invalid reviewed program labels')
        entries[entry['program_id']] = entry
    return entries


def _count(program):
    if isinstance(program.get('manager_count'), int):
        return program['manager_count']
    return _number(program['manager_count_label']) if program.get('manager_count_label') else None


def _label_mismatch(program, entry):
    """Why the reviewed label no longer fits the program, or None."""
    if program['institution_id'] != entry['institution_id']:
        return 'institution differs'
    if entry['source_url'] not in {e.get('url') for e in program.get('events') or []}:
        return 'reviewed original is not one of its notices'
    if 'commitment_label' in entry and _number(entry['commitment_label']) * 100_000_000 != program.get('commitment_amount_krw'):
        return 'amount differs'
    count = _count(program)
    if 'manager_count_label' in entry and count is not None and _number(entry['manager_count_label']) != count:
        return 'manager count differs'
    return None


def apply_labels(programs, entries):
    """Put the reviewed labels on in place; return (changed ids, holds).

    A label that no longer fits its program (a correction notice changed the amount, say) is left off
    that program only: the values read from the original stay, the program is listed in the holds,
    and the publication goes on for every other program (2027-01-01). A malformed review file still
    stops at load_labels."""
    changed, holds = [], []
    for program in programs:
        entry = entries.get(program['id'])
        if not entry:
            continue
        why = _label_mismatch(program, entry)
        if why:
            holds.append({'program_id': program['id'],
                          'reason': f'확인 필요: 검토한 표시 글({entry.get("commitment_label") or entry.get("manager_count_label")})이 '
                                    f'원문에서 읽은 값과 맞지 않아 입히지 않음 ({why}, 검토 {entry["reviewed_at"]})'})
            continue
        program.update({k: entry[k] for k in LABELS if k in entry})
        changed.append(program['id'])
    return changed, holds


def amount_reviews(entries):
    """{program_id: {'removed', 'values'}} for the fact guard: a reviewed offering takes the
    per-fund figures away, and the program must show the reviewed offering for that to stand."""
    return {pid: {'removed': REPLACED,
                  'values': {k: entry[k] for k in ('commitment_label', 'commitment_amount_krw', 'manager_count_label', 'segments')}}
            for pid, entry in entries.items() if 'segments' in entry}


def apply(programs, entries, holds=None):
    """Replace the reviewed figures in place; return the ids that changed.

    With a `holds` list (publication), a review that no longer fits its program, or one overtaken by a
    newer notice whose amount differs, is left off that program and listed (lp_review_guard)."""
    changed = []
    for program in programs:
        entry = entries.get(program['id'])
        if not entry:
            continue
        why = guard.mismatch(program, entry['institution_id'], entry['source_url'])
        if why:
            guard.stop_or_hold(holds, program['id'], f'검토한 출자 개요를 입히지 않음 ({why}, 검토 {entry["reviewed_at"]})',
                               'Reviewed terms institution differs' if why == 'institution differs'
                               else 'Reviewed terms original is not one of its notices')
            continue
        if holds is not None and entry.get('commitment_amount_krw'):
            side, reason = guard.decide(program, entry['source_url'], entry['reviewed_at'], entry['commitment_amount_krw'],
                                        program.get('commitment_amount_krw'),
                                        guard.sources(program, guard.AMOUNT_EVIDENCE), lambda a, b: a == b, '금액')
            if reason:
                holds.append(guard.hold(program['id'], reason))
            if side == 'read':
                continue
        program['fund_target_label'] = entry['fund_target_label']
        if 'segments' in entry:
            for key in REPLACED:
                program.pop(key, None)
            program.update(commitment_label=entry['commitment_label'], commitment_amount_krw=entry['commitment_amount_krw'],
                           manager_count_label=entry['manager_count_label'], segments=[dict(s) for s in entry['segments']])
        changed.append(program['id'])
    return changed
