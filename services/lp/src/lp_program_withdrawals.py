"""Take a published program out of the PE lists after a reviewed scope error.

The publisher only extends what was published (AGENTS.md: retain existing
URLs). When a reviewed official original shows that a public program is not a
PE recruitment at all (for example a venture-only call), it is listed in
`data/lp_program_withdrawals.json` with the original URL, the attachment
fingerprint and the quoted overview. The program then leaves the lists,
institution pages and the GP matrix, and its old address stays as a notice page
that says why and links to the institution page. Only programs that were
published before (or already withdrawn) get a notice page; a withdrawn id can
never be published again by a later run or a history import.
"""
from __future__ import annotations

from html import escape
import json
from pathlib import Path
import re

ENTRIES = Path(__file__).resolve().parents[3] / 'data' / 'lp_program_withdrawals.json'

ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,199}')
INSTITUTION = re.compile(r'[a-z][a-z0-9_]{0,79}')
SHA = re.compile(r'[0-9a-f]{64}')
FIELDS = {'program_id', 'institution_id', 'title', 'reason', 'source_url', 'attachment_url',
          'attachment_sha256', 'evidence', 'reviewed_at', 'reviewed_by'}
PUBLIC = ('institution_id', 'title', 'reason', 'source_url')


def load(path=ENTRIES):
    """Reviewed {program_id: entry}; a missing file means none."""
    if not path.exists():
        return {}
    entries = {}
    for entry in json.loads(path.read_text(encoding='utf-8'))['withdrawals']:
        if (not isinstance(entry, dict) or set(entry) != FIELDS
                or not ID.fullmatch(entry['program_id']) or entry['program_id'] in entries
                or not INSTITUTION.fullmatch(entry['institution_id'])
                or not entry['program_id'].startswith(entry['institution_id'].replace('_', '-') + '-')
                and not entry['program_id'].startswith(entry['institution_id'] + '-')
                or not all(isinstance(entry[k], str) and entry[k].strip() for k in FIELDS)
                or not entry['source_url'].startswith('https://')
                or not entry['attachment_url'].startswith('https://')
                or not SHA.fullmatch(entry['attachment_sha256'])
                or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', entry['reviewed_at'])):
            raise ValueError('Invalid reviewed program withdrawal')
        entries[entry['program_id']] = entry
    return entries


def apply(current, programs, entries):
    """Return (kept programs, {id: public record}) for previously public withdrawn ids."""
    before = {p['id'] for p in current.get('programs', [])} | set(current.get('program_withdrawals') or {})
    kept, withdrawn = [], dict(current.get('program_withdrawals') or {})
    for program in programs:
        if program['id'] in entries:
            if program['institution_id'] != entries[program['id']]['institution_id']:
                raise ValueError('Program withdrawal institution differs')
            continue
        kept.append(program)
    for program_id, entry in entries.items():
        if program_id in before:
            withdrawn[program_id] = {k: entry[k] for k in PUBLIC}
    live = {p['id'] for p in kept}
    if live & set(withdrawn):
        raise ValueError('Withdrawn program is published again')
    return kept, dict(sorted(withdrawn.items()))


def page(program_id, record, institution_name=''):
    institution = f"institution-{record['institution_id']}.html"
    name = escape(institution_name or record['institution_id'], quote=True)
    title = escape(record['title'], quote=True)
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{title} | 목록에서 내린 사업</title>
<meta name="robots" content="noindex, follow">
<style>body{{font-family:system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px;line-height:1.6;color:#1f2933;background:#fff}}a{{color:#1d4ed8}}</style>
</head><body>
<main data-program-withdrawn="{escape(program_id, quote=True)}">
<h1>{title}</h1>
<p>이 사업은 PE 출자사업 목록에서 내렸습니다.</p>
<p>사유: {escape(record['reason'], quote=True)}</p>
<p><a href="{escape(record['source_url'], quote=True)}" rel="noopener">공식 원문 보기</a></p>
<p><a href="{institution}">{name} 기관 페이지로 이동</a> · <a href="index.html">출자사업 목록</a></p>
</main></body></html>
'''


def pages(withdrawn, names=None):
    names = names or {}
    return {f'program-{pid}.html': page(pid, record, names.get(record['institution_id'], ''))
            for pid, record in withdrawn.items()}
