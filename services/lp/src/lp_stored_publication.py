"""Read back, from the database only, the public LP state a run has just stored.

The public address can be unavailable for reasons that have nothing to do with the
data (a hosting plan, a manual upload host), and a screen check against it then
fails even though the publication is stored. This check reads the stored state
itself, in a read-only transaction, and compares it with what the run says it
stored: the run id, the number of programs, a fingerprint of the program ids, a
fingerprint of the whole program content (deadlines, amounts, managers: 12/31 review,
a run whose ids and pages were right but whose content was wrong passed), the alias
and withdrawal addresses, and every page the run must serve with the text that page
must contain. It never writes and never fetches a web page.
"""

from __future__ import annotations

import hashlib

STATE = 'lp_program_private.program_state'


class StoredMismatch(AssertionError):
    """The database does not hold the publication this run reported."""


def fingerprint(program_ids) -> str:
    """Order-free fingerprint of a set of program ids (duplicates count)."""
    return hashlib.sha256('\n'.join(sorted(program_ids)).encode('utf-8')).hexdigest()


def content_fingerprint(programs) -> str:
    """Fingerprint of the programs' full content, the same before saving and after reading back."""
    import json

    def plain(value):
        # jsonb hands a whole-number float such as 1e16 back as an integer: count both alike.
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, dict):
            return {k: plain(v) for k, v in value.items()}
        if isinstance(value, list):
            return [plain(v) for v in value]
        return value
    raw = json.dumps(plain(programs), ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def read_state(conn, page_markers=()):
    """{run_id, updated_at, program_ids, program_aliases, program_withdrawals, missing_pages, kept_previous_facts,
    program_withdrawal_checks}.

    Use a connection from connect(), whose transactions are read only.

    page_markers: (page name, text it must contain). Only the names whose page is
    absent or lacks its text come back, so no page body leaves the database.
    """
    row = conn.execute(
        f"SELECT run_id, updated_at::text, "
        f"COALESCE((SELECT jsonb_agg(p->>'id') FROM jsonb_array_elements(data->'programs') p), '[]'::jsonb), "
        f"COALESCE(data->'program_aliases', '{{}}'::jsonb), "
        f"COALESCE(data->'program_withdrawals', '{{}}'::jsonb), "
        f"COALESCE(data->'kept_previous_facts', '[]'::jsonb), "
        f"COALESCE(data->'programs', '[]'::jsonb), "
        f"COALESCE(data->'program_withdrawal_checks', '{{}}'::jsonb) "
        f"FROM {STATE} WHERE id=1").fetchone()
    if row is None:
        raise StoredMismatch('No stored LP publication')
    run_id, updated_at, ids, aliases, withdrawals, kept, programs, withdrawal_checks = row
    names = [name for name, _ in page_markers]
    markers = [marker for _, marker in page_markers]
    missing = []
    if names:
        missing = [r[0] for r in conn.execute(
            f"SELECT n FROM {STATE} s, unnest(%s::text[], %s::text[]) AS m(n, marker) "
            "WHERE s.id=1 AND (NOT s.pages ? n OR strpos(s.pages->>n, marker) = 0) ORDER BY n",
            (names, markers)).fetchall()]
    if isinstance(withdrawals, dict):
        withdrawals = sorted(withdrawals)
    return {'run_id': run_id, 'updated_at': updated_at, 'program_ids': list(ids or []),
            'program_aliases': dict(aliases or {}), 'program_withdrawals': sorted(withdrawals or []),
            'missing_pages': missing, 'kept_previous_facts': list(kept or []),
            'program_withdrawal_checks': dict(withdrawal_checks or {}),
            'programs_sha256': content_fingerprint(programs or [])}


def stored_page(conn, name):
    """One stored page body (for a before/after comparison), or None."""
    row = conn.execute(f'SELECT pages->>%s FROM {STATE} WHERE id=1', (name,)).fetchone()
    return row[0] if row else None


def compare(expected: dict, stored: dict) -> dict:
    """Raise StoredMismatch unless the stored state is exactly this run's publication."""
    problems = []
    if stored['run_id'] != expected['run_id']:
        problems.append(f"stored run is {stored['run_id']}, this run is {expected['run_id']}")
    want, got = list(expected['program_ids']), list(stored['program_ids'])
    if len(got) != len(want):
        problems.append(f'stored {len(got)} programs, this run published {len(want)}')
    if fingerprint(got) != fingerprint(want):
        problems.append('stored program ids differ from this run')
    if not expected.get('programs_sha256'):
        # A receipt without the content fingerprint cannot show the stored content is this run's.
        problems.append("this run's receipt has no program content fingerprint (programs_sha256)")
    elif stored.get('programs_sha256') != expected['programs_sha256']:
        problems.append('stored program content differs from what this run prepared')
    if dict(stored['program_aliases']) != dict(expected.get('program_aliases', {})):
        problems.append('stored alias addresses differ from this run')
    if sorted(stored['program_withdrawals']) != sorted(expected.get('program_withdrawals', [])):
        problems.append('stored withdrawal addresses differ from this run')
    if stored.get('missing_pages'):
        problems.append(f"{len(stored['missing_pages'])} stored pages missing or incomplete, "
                        f"first {stored['missing_pages'][:3]}")
    if problems:
        raise StoredMismatch('; '.join(problems))
    return {'run_id': stored['run_id'], 'updated_at': stored['updated_at'], 'programs': len(got),
            'fingerprint': fingerprint(got), 'kept_previous_facts': stored.get('kept_previous_facts', []),
            'program_withdrawal_checks': stored.get('program_withdrawal_checks', {})}


def connect(url):
    """A connection whose every transaction is read only, set before the first query."""
    import psycopg
    return psycopg.connect(url, connect_timeout=20, prepare_threshold=None,
                           application_name='lp-stored-publication-check',
                           options='-c default_transaction_read_only=on')
