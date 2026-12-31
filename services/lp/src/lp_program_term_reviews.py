"""Reviewed corrections of a program's offering figures (amount, managers, fund size).

The notice reader takes figures from the original's text. Where a reviewer reads the
original and finds a figure taken from the wrong line (e.g. a minimum fund size read
as the per-fund commitment, 과기공 2025 상반기), an entry in
`data/lp_program_term_reviews.json` names the program and its original, quotes the
overview, and gives the figures to show. Every figure shown must be quoted in that
evidence; an entry whose program is not public changes nothing.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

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


def amount_reviews(entries):
    """{program_id: {'removed', 'values'}} for the fact guard: a reviewed offering takes the
    per-fund figures away, and the program must show the reviewed offering for that to stand."""
    return {pid: {'removed': REPLACED,
                  'values': {k: entry[k] for k in ('commitment_label', 'commitment_amount_krw', 'manager_count_label', 'segments')}}
            for pid, entry in entries.items() if 'segments' in entry}


def apply(programs, entries):
    """Replace the reviewed figures in place; return the ids that changed."""
    changed = []
    for program in programs:
        entry = entries.get(program['id'])
        if not entry:
            continue
        if program['institution_id'] != entry['institution_id']:
            raise ValueError('Reviewed terms institution differs')
        if entry['source_url'] not in {e.get('url') for e in program.get('events') or []}:
            raise ValueError('Reviewed terms original is not one of its notices')
        program['fund_target_label'] = entry['fund_target_label']
        if 'segments' in entry:
            for key in REPLACED:
                program.pop(key, None)
            program.update(commitment_label=entry['commitment_label'], commitment_amount_krw=entry['commitment_amount_krw'],
                           manager_count_label=entry['manager_count_label'], segments=[dict(s) for s in entry['segments']])
        changed.append(program['id'])
    return changed
