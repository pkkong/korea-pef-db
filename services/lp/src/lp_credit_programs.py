"""Label reviewed PE credit programs `크레딧` (user decision 2026-12-04).

Credit leagues and funds selected inside a PE recruitment (loans, mezzanine,
acquisition finance, Credit/Distressed) are public, but must be shown as
`크레딧` and kept apart from buyout/growth equity PE. Programs that are already
public were published as plain PE (the publisher only extends what it
published), so a reviewed entry in `data/lp_credit_programs.json` names the
program, the official original, the attachment fingerprint and the quoted
overview. The entry relabels the program's scope and, only where the program
has no amount of its own, adds the quoted amount and manager count.

An entry whose program is not public changes nothing; an entry whose quoted
amount is not in its own evidence is rejected.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

try:
    from . import lp_review_guard as guard
except ImportError:
    import lp_review_guard as guard

ENTRIES = Path(__file__).resolve().parents[3] / 'data' / 'lp_credit_programs.json'
CREDIT_SCOPE_LABEL = '크레딧'

ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,199}')
INSTITUTION = re.compile(r'[a-z][a-z0-9_]{0,79}')
SHA = re.compile(r'[0-9a-f]{64}')
FIELDS = {'program_id', 'institution_id', 'strategy', 'commitment_label', 'manager_count_label',
          'source_url', 'attachment_url', 'attachment_sha256', 'evidence', 'reviewed_at', 'reviewed_by'}
AMOUNT_FIELDS = ('commitment_amount_krw', 'commitment_label', 'list_commitment_label', 'per_fund_amount_krw')


def _compact(text):
    return re.sub(r'\s+', '', str(text))


def load(path=ENTRIES):
    """Reviewed {program_id: entry}; a missing file means none."""
    if not path.exists():
        return {}
    entries = {}
    for entry in json.loads(path.read_text(encoding='utf-8'))['credit_programs']:
        if (not isinstance(entry, dict) or set(entry) != FIELDS
                or not all(isinstance(entry[k], str) and entry[k].strip() for k in FIELDS)
                or not ID.fullmatch(entry['program_id']) or entry['program_id'] in entries
                or not INSTITUTION.fullmatch(entry['institution_id'])
                or not entry['program_id'].startswith(entry['institution_id'].replace('_', '-') + '-')
                or not entry['source_url'].startswith('https://')
                or not entry['attachment_url'].startswith('https://')
                or not SHA.fullmatch(entry['attachment_sha256'])
                or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', entry['reviewed_at'])
                # The shown amount, count and strategy must be quoted from the reviewed overview.
                or not all(_compact(entry[k]) in _compact(entry['evidence'])
                           for k in ('commitment_label', 'manager_count_label', 'strategy'))):
            raise ValueError('Invalid reviewed credit program')
        entries[entry['program_id']] = entry
    return entries


def apply(programs, entries, holds=None):
    """Relabel public credit programs in place; return the ids that were labelled.

    With a `holds` list (publication), a review that no longer fits its program is left off that
    program and listed; the others still publish (lp_review_guard)."""
    labelled = []
    for program in programs:
        entry = entries.get(program['id'])
        if not entry:
            continue
        why = guard.mismatch(program, entry['institution_id'], entry['source_url'])
        if why:
            guard.stop_or_hold(holds, program['id'], f'검토한 크레딧 표시를 입히지 않음 ({why})',
                               'Credit program institution differs' if why == 'institution differs'
                               else 'Credit program original is not one of its notices')
            continue
        program['asset_scope'] = CREDIT_SCOPE_LABEL
        program['credit_strategy'] = {'text': entry['strategy'], 'source_url': entry['source_url']}
        if not any(program.get(k) for k in AMOUNT_FIELDS):
            program['commitment_label'] = entry['commitment_label']
        if not program.get('manager_count_label') and not program.get('manager_count'):
            program['manager_count_label'] = entry['manager_count_label']
        labelled.append(program['id'])
    return labelled


def is_credit(program):
    return str(program.get('asset_scope') or '') == CREDIT_SCOPE_LABEL
