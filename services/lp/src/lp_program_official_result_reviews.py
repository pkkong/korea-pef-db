"""Reviewed official selection results the notice reader did not attach to their program.

A result notice can be filed under a different program key than the call it answers
(산업은행 세컨더리 소형 재공고: results titled "세컨더리 펀드(재공고)』"). An entry in
`data/lp_program_official_result_reviews.json` names the program, the official result
notice (its board number and publication date) and quotes the result table. Every
manager and league shown must be quoted; the notice number must be in its URL.
Application and screening notices are not results and are never entered here.
An official roster the reader attached itself wins: the entry then changes nothing.
This is separate from press-reported results (lp_reported_results).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

try:
    from . import lp_review_guard as guard
except ImportError:
    import lp_review_guard as guard

ENTRIES = Path(__file__).resolve().parents[3] / 'data' / 'lp_program_official_result_reviews.json'
FIELDS = {'program_id', 'institution_id', 'original_url', 'result_url', 'notice_number', 'announced_date',
          'evidence', 'managers', 'reviewed_at', 'reviewed_by'}
DAY = re.compile(r'\d{4}-\d{2}-\d{2}')


def _compact(text):
    return re.sub(r'\s+', '', str(text))


def _valid(entry):
    if not isinstance(entry, dict) or set(entry) != FIELDS:
        return False
    if not all(isinstance(entry[k], str) and entry[k].strip() for k in FIELDS - {'managers'}):
        return False
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,199}', entry['program_id']) or not re.fullmatch(r'\d{3,12}', entry['notice_number']):
        return False
    if not all(entry[k].startswith('https://') for k in ('original_url', 'result_url')) or entry['notice_number'] not in entry['result_url']:
        return False
    if not DAY.fullmatch(entry['announced_date']) or not DAY.fullmatch(entry['reviewed_at']):
        return False
    managers, evidence = entry['managers'], _compact(entry['evidence'])
    if not isinstance(managers, list) or not managers:
        return False
    names = [m.get('name') if isinstance(m, dict) else None for m in managers]
    if len(set(names)) != len(names):
        return False
    return all(isinstance(m, dict) and set(m) == {'name', 'league'}
               and all(isinstance(m[k], str) and m[k].strip() and _compact(m[k]) in evidence for k in ('name', 'league'))
               for m in managers)


def load(path=ENTRIES):
    """Reviewed {program_id: entry}; a missing file means none."""
    if not path.exists():
        return {}
    entries = {}
    for entry in json.loads(path.read_text(encoding='utf-8'))['official_result_reviews']:
        if not _valid(entry) or entry['program_id'] in entries:
            raise ValueError('Invalid reviewed official result')
        entries[entry['program_id']] = entry
    return entries


def apply(programs, entries, holds=None):
    """Attach the reviewed official roster in place; return the ids that changed.

    With a `holds` list (publication), a review that no longer fits its program is left off that
    program and listed; the others still publish (lp_review_guard)."""
    changed = []
    for program in programs:
        entry = entries.get(program['id'])
        if not entry or program.get('selected_gps'):
            continue
        why = guard.mismatch(program, entry['institution_id'], entry['original_url'])
        if why:
            guard.stop_or_hold(holds, program['id'], f'검토한 선정 결과를 붙이지 않음 ({why}, 검토 {entry.get("reviewed_at", "")})',
                               'Reviewed result institution differs' if why == 'institution differs'
                               else 'Reviewed result original is not one of its notices')
            continue
        events = program.get('events') or []
        if entry['announced_date'] <= max(e['date'] for e in events if e.get('url') == entry['original_url']):
            guard.stop_or_hold(holds, program['id'], f'검토한 선정 결과가 공고보다 늦지 않아 붙이지 않음 ({entry["announced_date"]})',
                               'Reviewed result is not later than its notice')
            continue
        url, day = entry['result_url'], entry['announced_date']
        if url not in {e.get('url') for e in events}:
            program['events'] = events + [{'type': '선정 결과', 'date': day, 'title': '선정 결과', 'url': url}]
        stages = [s for s in program.get('schedule_stages') or [] if s.get('stage') != 'selection']
        program['schedule_stages'] = stages + [{
            'stage': 'selection', 'label': '선정 결과', 'original_label': '선정 결과', 'status': 'confirmed',
            'date': day, 'precision': 'date', 'detail': '', 'source_url': url, 'show_source': True}]
        institution = program['institution_id']
        program['selected_gps'] = [{'name': m['name'], 'id': f'{institution}-' + hashlib.sha256(m['name'].encode()).hexdigest()[:16],
                                    'source_url': url, 'asset_scope': program.get('asset_scope', 'PE'),
                                    'identity_match': 'reviewed_official_result'} for m in entry['managers']]
        program.setdefault('gp_tracks', {}).update({m['name']: m['league'] for m in entry['managers']})
        program.setdefault('manager_list_sources', {})['selected_gps'] = url
        program['status'] = '선정 완료'
        changed.append(program['id'])
    return changed
