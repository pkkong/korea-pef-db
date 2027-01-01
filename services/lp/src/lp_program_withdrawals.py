"""Take a published program out of the PE lists after a reviewed scope error.

The publisher only extends what was published (AGENTS.md: retain existing
URLs). When a reviewed official original shows that a public program is not a
PE recruitment at all (for example a venture-only call), it is listed in
`data/lp_program_withdrawals.json` with the original URL, the attachment
fingerprint and the quoted overview. A notice on a site the project does not
quote (lp_public_guard) never carries the quote: its entry keeps the attachment
address and fingerprint and the SHA-256 of the quoted text instead, all of them
required. `verify` compares the attachment fingerprint with an original the run
holds (addresses compared after percent-decoding). A different fingerprint keeps
the program withdrawn and marks it '원문이 바뀜, 다시 검토 필요' without stopping
the run; an entry with no held original is reported as not checked. Both reach
the run summary (`summary_markdown`), never passed silently. The program then leaves the lists,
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
from urllib.parse import unquote

try:
    from . import lp_public_guard as guard
except ImportError:
    import lp_public_guard as guard

ENTRIES = Path(__file__).resolve().parents[3] / 'data' / 'lp_program_withdrawals.json'

ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,199}')
INSTITUTION = re.compile(r'[a-z][a-z0-9_]{0,79}')
SHA = re.compile(r'[0-9a-f]{64}')
FIELDS = {'program_id', 'institution_id', 'title', 'reason', 'source_url', 'attachment_url',
          'attachment_sha256', 'evidence', 'reviewed_at', 'reviewed_by'}
# A notice on a site the project does not quote: the quote is replaced by the SHA-256 of its text.
FINGERPRINTED = FIELDS - {'evidence', 'reviewed_by'} | {'evidence_sha256'}
PUBLIC = ('institution_id', 'title', 'reason', 'source_url')


def load(path=ENTRIES):
    """Reviewed {program_id: entry}; a missing file means none."""
    if not path.exists():
        return {}
    entries = {}
    for entry in json.loads(path.read_text(encoding='utf-8'))['withdrawals']:
        quoted = isinstance(entry, dict) and set(entry) == FIELDS
        if (not isinstance(entry, dict) or set(entry) not in (FIELDS, FINGERPRINTED)
                or quoted and (guard.unquoted(entry['source_url']) or guard.unquoted(entry['attachment_url']))
                or not ID.fullmatch(entry['program_id']) or entry['program_id'] in entries
                or not INSTITUTION.fullmatch(entry['institution_id'])
                or not entry['program_id'].startswith(entry['institution_id'].replace('_', '-') + '-')
                and not entry['program_id'].startswith(entry['institution_id'] + '-')
                or not all(isinstance(entry[k], str) and entry[k].strip() for k in entry)
                or '\n' in entry['reason']
                or not quoted and not SHA.fullmatch(entry['evidence_sha256'])
                or guard.contacts(entry['title'] + ' ' + entry['reason'])
                or not entry['source_url'].startswith('https://')
                or not entry['attachment_url'].startswith('https://')
                or not SHA.fullmatch(entry['attachment_sha256'])
                or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', entry['reviewed_at'])):
            raise ValueError('Invalid reviewed program withdrawal')
        entries[entry['program_id']] = entry
    return entries


def _address(url):
    """One spelling of an address: percent-decoded, so '%28' and '(' are the same."""
    return unquote(url or '')


def verify(entries, notices):
    """{'matched', 'unchecked', 'changed'} program ids, against the attachment fingerprints held now.

    A withdrawal stays withdrawn whatever this finds; 'changed' only asks for a new review."""
    held = {}
    for notice in notices:
        for url, digest in ((notice or {}).get('attachment_hashes') or {}).items():
            held.setdefault(_address(url), set()).add(digest)
    result = {'matched': [], 'unchecked': [], 'changed': []}
    for program_id, entry in sorted(entries.items()):
        digests = held.get(_address(entry['attachment_url']))
        if digests is None:
            result['unchecked'].append(program_id)
        elif digests != {entry['attachment_sha256']}:
            result['changed'].append(program_id)
        else:
            result['matched'].append(program_id)
    return result


CHANGED_REASON = '내린 사업의 원문이 바뀜, 다시 검토 필요(첨부 지문이 검토 때와 다름)'


def summary_markdown(checks):
    """The run summary lines: counts and program ids only."""
    checks = checks or {}
    names = lambda ids: ' (' + ', '.join(ids) + ')' if ids else ''
    return '\n'.join([
        f"### LP 내린 사업 원문 확인: 맞음 {len(checks.get('matched', []))}건",
        '',
        f"원문이 바뀜, 다시 검토 필요: {len(checks.get('changed', []))}건" + names(checks.get('changed', [])),
        f"가진 원문이 없어 맞춰 보지 못함: {len(checks.get('unchecked', []))}건" + names(checks.get('unchecked', [])),
        ''])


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
