"""Run the LP publication on stored collection files without saving anything, and compare.

    rehearse_lp_publication.py baseline --code-root DIR --expected-run RUN --expected-programs N
            --expected-sha256 HEX --out-dir DIR [--verify-only]
        reads the stored state once (read only) and exports it with the publisher of DIR, the
        way the daily collection exports its baseline. The stored run id, number of programs
        and fingerprint of the programs (computed in the database) must be the expected ones,
        or it stops. With --verify-only it only reads them again and compares them with the
        card written before (the stored state must not have changed during the rehearsal).
        It refuses to run in the daily collection windows (weekdays 09:00-11:30 and
        15:00-17:30 Korea time).

    rehearse_lp_publication.py run --code-root DIR --inputs DIR --baseline-dir DIR --label NAME --output SUMMARY.json
        imports the publisher of the checkout at DIR (main, or a branch under review), runs
        its own main() on the collection files in --inputs and stops at the save: the save
        function is replaced by one that only captures what would have been stored. Every
        database connection opened anywhere in the process goes through a guard that
        allows only reads, each inside a READ ONLY transaction: SELECT and SHOW with the
        functions in ALLOWED_FUNCTIONS, SET TRANSACTION (isolation level, READ ONLY) and SET
        LOCAL of the timeouts in ALLOWED_SETTINGS. Anything else is refused, including SET of
        transaction_read_only and set_config(). The database address comes only from
        LP_SUPABASE_DB_URL; without it the run stops (it never falls back to another address).
        Before the publisher runs, a read-only query records in the summary whether that
        account could write (superuser, row security bypass, tables it may change).
        Both sides reuse the one exported baseline (--reuse-baseline) and stop if the stored
        run is no longer the exported one; both run on the same fixed clock (the baseline's),
        so a field that differs is a difference of the code, not of the time.

    rehearse_lp_publication.py compare A.json B.json --output DIFF.json --markdown DIFF.md [--input-card CARD.json]
        names, per program, the fields that differ (no values), the pages that differ and
        whether each mentions a program that differs, the data keys that differ, each kept
        previous fact with whether main lost that field and the branch kept the stored value,
        and a verdict per check. public_notice_context is compared row by row: it may differ only
        when every row that differs belongs to a program that differs and is listed in
        notice_context_programs of the expected-events file; a row of no program, a row added or
        removed, or a row of any other program stops the rehearsal.

On an error only the kind of error is printed (no message: a database error can name the server).

The summaries and the difference are uploaded as artifacts of a public repository, so they
hold only program ids, field names, page paths, counts and SHA-256 values: no notice text,
no attachment text, no amounts or dates, no database values and no secrets.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

INPUT_FILES = {
    '--collection': 'kgrowth-collection.json',
    '--priority-collection': 'lp-priority-collection.json',
    '--shared-collection': 'lp-shared-collection.json',
    '--institution-collection': 'lp-institution-collection.json',
}
_ALLOWED = re.compile(r'\s*(SELECT|SHOW|SET\s+LOCAL|SET\s+TRANSACTION)\b', re.I)
_WRITE_WORDS = re.compile(r'\b(INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE|GRANT|REVOKE|COPY|VACUUM|'
                          r'CALL|DO|LOCK|COMMENT|REFRESH|REINDEX|CLUSTER|INTO|nextval|setval|pg_notify|lo_\w+|dblink\w*)\b', re.I)
# The timeouts the publisher sets; any other SET LOCAL (transaction_read_only, role, ...) is refused.
ALLOWED_SETTINGS = ('statement_timeout', 'lock_timeout', 'idle_in_transaction_session_timeout')
_SET_LOCAL = re.compile(r'\s*SET\s+LOCAL\s+(\w+)\s*(?:=|\bTO\b)\s*(?:\'\'|\d+)\s*;?\s*', re.I)
_SET_TRANSACTION = re.compile(r'\s*SET\s+TRANSACTION(?:\s+ISOLATION\s+LEVEL\s+(?:READ\s+COMMITTED|REPEATABLE\s+READ|SERIALIZABLE))?'
                              r'(\s+READ\s+ONLY)?\s*;?\s*', re.I)
_SHOW = re.compile(r'\s*SHOW\s+\w+\s*;?\s*', re.I)
# The functions the publisher's reads use, plus has_table_privilege for the account check.
# Any other call (set_config, pg_advisory_lock, pg_terminate_backend, ...) is refused.
ALLOWED_FUNCTIONS = frozenset((
    'btrim', 'coalesce', 'count', 'decode', 'encode', 'has_table_privilege', 'jsonb_agg', 'jsonb_array_elements',
    'jsonb_build_object', 'jsonb_typeof', 'md5', 'now', 'octet_length', 'sha256', 'string_agg', 'strpos',
    'substring', 'sum', 'to_jsonb', 'to_regclass', 'unnest', 'jsonb_array_length', 'convert_to'))
_NOT_CALLS = frozenset(('in', 'any', 'all', 'some', 'exists', 'values', 'over', 'filter', 'and', 'or', 'not', 'on',
                        'from', 'where', 'select', 'join', 'using', 'when', 'then', 'else', 'is', 'as', 'with',
                        'array', 'row', 'distinct', 'by', 'lateral'))
_CALL = re.compile(r'(?<![\w.$"])((?:"?[A-Za-z_][\w$]*"?\s*\.\s*)?"?[A-Za-z_][\w$]*"?)\s*\(')


class RehearsalRefused(RuntimeError):
    """A statement or connection the rehearsal does not allow."""


class Captured(Exception):
    def __init__(self, data, pages, report):
        super().__init__('captured before save')
        self.data, self.pages, self.report = data, pages, report


def _strip_literals(sql):
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def _bare(sql):
    """The statement without string literals and comments; refused if it cannot be read plainly."""
    bare = _strip_literals(sql)
    bare = re.sub(r'--[^\n]*', ' ', bare)
    bare = re.sub(r'/\*.*?\*/', ' ', bare, flags=re.S)
    if '/*' in bare or '*/' in bare or re.search(r'\$\w*\$', bare):
        raise RehearsalRefused('rehearsal statements are read plainly: no nested comments or dollar quoting')
    if ';' in bare.rstrip().rstrip(';'):
        raise RehearsalRefused('rehearsal sends one statement at a time')
    return bare


def unlisted_functions(bare):
    found = []
    for match in _CALL.finditer(bare):
        if re.search(r'\bAS\s*$', bare[:match.start()], re.I):
            continue  # a column list of an alias: unnest(...) AS k(u, h)
        name = re.sub(r'[\s"]', '', match.group(1)).lower()
        if name in _NOT_CALLS:
            continue
        if name.startswith('pg_catalog.'):
            name = name[len('pg_catalog.'):]
        if name not in ALLOWED_FUNCTIONS:
            found.append(name)
    return found


def check_statement(sql):
    """Refuses what a rehearsal never sends; returns the statement without literals."""
    bare = _bare(sql)
    if not _ALLOWED.match(bare) or _WRITE_WORDS.search(bare):
        raise RehearsalRefused('rehearsal sends reads only')
    if re.match(r'\s*SET\s+LOCAL\b', bare, re.I):
        setting = _SET_LOCAL.fullmatch(bare)
        if not setting or setting.group(1).lower() not in ALLOWED_SETTINGS:
            raise RehearsalRefused('rehearsal sets only the statement, lock and idle timeouts')
    elif re.match(r'\s*SET\b', bare, re.I):
        if not _SET_TRANSACTION.fullmatch(bare):
            raise RehearsalRefused('rehearsal transactions stay read only')
    elif re.match(r'\s*SHOW\b', bare, re.I):
        if not _SHOW.fullmatch(bare):
            raise RehearsalRefused('rehearsal shows one setting at a time')
    unlisted = unlisted_functions(bare)
    if unlisted:
        raise RehearsalRefused('rehearsal calls only listed functions; refused: ' + ', '.join(sorted(set(unlisted))))
    return bare


class ReadOnlyConnection:
    """A psycopg connection where each transaction is READ ONLY and only reads are sent."""

    def __init__(self, real):
        self._real, self._fresh = real, True

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, *exc):
        self._fresh = True
        return self._real.__exit__(*exc)

    def close(self):
        return self._real.close()

    def commit(self):
        self._fresh = True
        return self._real.commit()

    def rollback(self):
        self._fresh = True
        return self._real.rollback()

    def execute(self, sql, params=None, **kwargs):
        text = sql if isinstance(sql, str) else str(sql)
        bare = check_statement(text)
        if self._fresh:
            self._fresh = False
            if re.match(r'\s*SET\s+TRANSACTION\b', bare, re.I):
                if not re.search(r'\bREAD\s+ONLY\b', bare, re.I):
                    text = text.rstrip().rstrip(';') + ' READ ONLY'
            else:
                self._real.execute('SET TRANSACTION READ ONLY')
        elif re.match(r'\s*SET\s+TRANSACTION\b', bare, re.I) and not re.search(r'\bREAD\s+ONLY\b', bare, re.I):
            raise RehearsalRefused('rehearsal transactions stay read only')
        return self._real.execute(text, params, **kwargs) if params is not None else self._real.execute(text, **kwargs)

    def __getattr__(self, name):
        raise RehearsalRefused(f'connection.{name} is not used in a rehearsal')


def guard_psycopg(psycopg_module):
    real_connect = psycopg_module.connect

    def connect(*args, **kwargs):
        if kwargs.get('autocommit'):
            raise RehearsalRefused('autocommit connections are not used in a rehearsal')
        return ReadOnlyConnection(real_connect(*args, **kwargs))

    psycopg_module.connect = connect
    return connect


def _sha(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def _hold_rows(data):
    counts = Counter()
    for key, value in data.items():
        if not key.endswith('holds') or not isinstance(value, list):
            continue
        for hold in value:
            if isinstance(hold, dict):
                counts[(key, str(hold.get('stage') or ''), str(hold.get('institution_id') or hold.get('institution') or ''))] += 1
    return [{'list': k, 'stage': s, 'institution_id': i, 'count': n} for (k, s, i), n in sorted(counts.items())]


EMPTY = frozenset(_sha(v) for v in (None, '', [], {}))


def _fields(program):
    return {str(k): _sha(v) for k, v in program.items()}


def _events(program):
    """One fingerprint per event, so a lost event can be told from an added one."""
    events = program.get('events')
    return sorted({_sha(e) for e in events}) if isinstance(events, list) else []


def _page_text(page):
    if isinstance(page, bytes):
        return page.decode('utf-8', 'replace')
    return page if isinstance(page, str) else json.dumps(page, ensure_ascii=False, default=str)


def _page_programs(pages, ids):
    """For each page, the program ids it mentions (ids are public; no page text is kept)."""
    if not isinstance(pages, dict):
        return {}
    out = {}
    for path, page in pages.items():
        text = _page_text(page)
        out[str(path)] = sorted(i for i in ids if i in text)
    return out


NOTICE_CONTEXT = 'public_notice_context'
# The id that ties a row of public_notice_context to a program, per list; a row of any other list
# (institutions) or without that id belongs to no program, and a change in it is never allowed.
CONTEXT_ROW_PROGRAM = {'programs': 'id', 'notices': 'noticeId', 'fundCommitments': 'programId'}


def _context_rows(context):
    """{row key: [program id or '', fingerprint]} for each row of public_notice_context (no values):
    a list's rows are keyed by list name and position, a value outside the lists by its key."""
    if not isinstance(context, dict):
        return {'': ['', _sha(context)]} if context is not None else {}
    rows = {}
    for key, value in context.items():
        if isinstance(value, list):
            field = CONTEXT_ROW_PROGRAM.get(key)
            for i, row in enumerate(value):
                owner = str(row.get(field) or '') if field and isinstance(row, dict) else ''
                rows[f'{key}#{i}'] = [owner, _sha(row)]
        else:
            rows[str(key)] = ['', _sha(value)]
    return rows


def context_rows_differ(a, b):
    """The rows of public_notice_context that differ, with the program each belongs to on either side."""
    ra, rb = a.get('notice_context_rows') or {}, b.get('notice_context_rows') or {}
    return {k: sorted({(ra.get(k) or ['', ''])[0], (rb.get(k) or ['', ''])[0]})
            for k in sorted(set(ra) | set(rb)) if ra.get(k) != rb.get(k)}


def summarize(data, pages, report, baseline=None, label='', card=None):
    programs = {p['id']: p for p in data.get('programs', []) if isinstance(p, dict) and 'id' in p}
    before = {p['id']: p for p in (baseline or {}).get('programs', []) if isinstance(p, dict) and 'id' in p}
    changed = {}
    for pid, program in programs.items():
        if pid in before:
            fields = sorted(k for k in set(program) | set(before[pid]) if _sha(program.get(k)) != _sha(before[pid].get(k)))
            if fields:
                changed[pid] = fields
    kept = []
    for item in data.get('kept_previous_facts', []) or []:
        if not isinstance(item, dict):
            continue
        row = {k: str(item.get(k)) for k in ('program_id', 'id', 'field', 'group', 'state', 'since') if item.get(k) is not None}
        if isinstance(item.get('lost'), list):
            row['lost'] = [str(f) for f in item['lost'] if re.fullmatch(r'[a-z_]{1,40}', str(f))]
        kept.append(row)
    ids = set(programs) | set(before)
    return {
        'label': label,
        'programs': len(programs),
        'program_sha256': {pid: _sha(p) for pid, p in sorted(programs.items())},
        'programs_by_institution': dict(sorted(Counter(str(p.get('institution_id')) for p in programs.values()).items())),
        'against_stored': None if baseline is None else {
            'added': sorted(set(programs) - set(before)), 'removed': sorted(set(before) - set(programs)),
            'changed_fields': changed},
        'kept_previous': kept,
        'holds': _hold_rows(data),
        'notices_in_collection': len(report.get('notices', []) or []),
        'pages': len(pages),
        'page_sha256': {str(path): _sha(page) for path, page in sorted(pages.items(), key=lambda kv: str(kv[0]))}
        if isinstance(pages, dict) else {},
        'data_keys': sorted(data),
        'data_key_sha256': {str(k): _sha(v) for k, v in sorted(data.items(), key=lambda kv: str(kv[0])) if k != 'programs'},
        'notice_context_rows': _context_rows(data.get(NOTICE_CONTEXT)),
        'program_fields': {pid: _fields(p) for pid, p in sorted(programs.items())},
        'stored_fields': {pid: _fields(p) for pid, p in sorted(before.items())},
        'event_sha256': {pid: _events(p) for pid, p in sorted(programs.items())},
        'stored_event_sha256': {pid: _events(p) for pid, p in sorted(before.items())},
        'page_programs': _page_programs(pages, ids),
        'judge': sum(1 for k in kept if k.get('state') in ('unclear', 'emptied')),
        'baseline': card,
    }


# The data keys a branch may add or change on purpose; any other key that differs stops the rehearsal.
EXPECTED_DATA_CHANGES = {
    'kept_previous_facts': 'the branch keeps a published fact the collection lost (fact guard)',
    'program_holds': 'each kept fact is also listed as a program hold',
}
TIME_ONLY_FIELDS = ('checked_at',)
# The daily collection runs at 00:20 and 06:20 UTC on weekdays; a rehearsal stays out of its way.
COLLECTION_WINDOWS_UTC = ((0, 0, 2, 30), (6, 0, 8, 30))


def in_collection_window(now):
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return any(h1 * 60 + m1 <= minutes < h2 * 60 + m2 for h1, m1, h2, m2 in COLLECTION_WINDOWS_UTC)


IDENTITY_SQL = ("SELECT run_id, jsonb_array_length(data->'programs'), "
                "encode(sha256(convert_to((data->'programs')::text, 'UTF8')), 'hex') "
                "FROM lp_program_private.program_state WHERE id=1")


def stored_identity(psycopg_module, url):
    """The stored run id, number of programs and fingerprint of the programs, read in the database."""
    with psycopg_module.connect(url) as conn:
        row = conn.execute(IDENTITY_SQL).fetchone()
    if not row:
        raise RehearsalRefused('no stored LP state')
    return {'run_id': str(row[0]), 'programs': int(row[1]), 'programs_sha256': str(row[2])}


BASELINE, REVISION, CARD = 'baseline.json', 'baseline-revision.json', 'baseline-card.json'


def take_baseline(code_root, out_dir, expected, now=None):
    """Export the stored state once, as the daily collection does, after checking it is the expected one."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    if in_collection_window(now):
        raise RehearsalRefused('inside a daily collection window; run the rehearsal at another time')
    url = rehearsal_url()
    os.environ['SUPABASE_DB_URL'] = url
    sys.path.insert(0, str(Path(code_root).resolve() / 'services/lp/src'))
    import psycopg
    guard_psycopg(psycopg)
    found = stored_identity(psycopg, url)
    if found != expected:
        raise RehearsalRefused('the stored state is not the expected one: ' + ', '.join(
            k for k in ('run_id', 'programs', 'programs_sha256') if found.get(k) != expected.get(k)))
    publisher = importlib.import_module('publish_lp_programs')
    with publisher.connect() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        conn.execute("SET LOCAL statement_timeout='120s'")
        state, reviews = publisher.publication_revision(conn)
        value = publisher.baseline(conn, review_decisions=reviews)
    raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
    if not state or str(state[0]) != expected['run_id'] or len(value.get('programs', [])) != expected['programs']:
        raise RehearsalRefused('the stored state changed while it was exported')
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / BASELINE).write_bytes(raw)
    (out / REVISION).write_text(json.dumps({'publication': publisher.baseline_publication(state),
                                            'sha256': hashlib.sha256(raw).hexdigest()}))
    card = {**found, 'export_sha256': hashlib.sha256(raw).hexdigest(), 'clock': now.replace(microsecond=0).isoformat()}
    (out / CARD).write_text(json.dumps(card, sort_keys=True))
    return card


def verify_baseline(card):
    url = rehearsal_url()
    import psycopg
    guard_psycopg(psycopg)
    found = stored_identity(psycopg, url)
    if found != {k: card[k] for k in ('run_id', 'programs', 'programs_sha256')}:
        raise RehearsalRefused('the stored state changed during the rehearsal')
    return found


def _fixed_clock(datetime_class, clock):
    fixed = datetime_class.fromisoformat(clock)

    class FixedDatetime(datetime_class):
        @classmethod
        def now(cls, tz=None):
            return fixed if tz is None else fixed.astimezone(tz)

        @classmethod
        def utcnow(cls):
            return fixed.replace(tzinfo=None)

    return FixedDatetime


# Every publisher function that writes to the database or uploads: each raises in a rehearsal,
# so a path that skips publish_prepared still cannot save (the connection guard is the other wall).
WRITE_FUNCTIONS = ('publish_prepared', 'store_documents', 'store_collection_report', 'offload_collection_report',
                   'offload_document_evidence', 'store_report_locator', 'store_public_state', 'check_state_copy')


def block_writes(publisher):
    def refuse(name):
        def blocked(*args, **kwargs):
            raise RehearsalRefused(f'{name} writes; a rehearsal saves nothing')
        return blocked
    for name in WRITE_FUNCTIONS:
        if hasattr(publisher, name):
            setattr(publisher, name, refuse(name))


ACCOUNT_SQL = (
    "SELECT r.rolsuper, r.rolbypassrls, (SELECT count(*) FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind IN ('r','p') "
    "AND n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' "
    "AND has_table_privilege(c.oid,'INSERT,UPDATE,DELETE,TRUNCATE')) "
    "FROM pg_catalog.pg_roles r WHERE r.rolname=current_user")


def account_power(psycopg_module, url):
    """Whether the rehearsal account could write, read in a READ ONLY transaction (counts only)."""
    with psycopg_module.connect(url) as conn:
        superuser, bypass_rls, tables = conn.execute(ACCOUNT_SQL).fetchone()
        default_read_only = conn.execute('SHOW default_transaction_read_only').fetchone()[0]
    power = {'superuser': bool(superuser), 'bypass_rls': bool(bypass_rls), 'tables_it_can_change': int(tables),
             'default_read_only': str(default_read_only)}
    power['can_write'] = power['superuser'] or power['tables_it_can_change'] > 0
    return power


def rehearsal_url(environ=None):
    """The LP read address. A missing one stops the run: there is no fallback to the write account."""
    environ = os.environ if environ is None else environ
    url = (environ.get('LP_SUPABASE_DB_URL') or '').strip()
    if not url:
        raise RehearsalRefused('LP_SUPABASE_DB_URL is not set; the rehearsal does not use another address')
    return url


def rehearse(code_root, inputs, label, baseline_dir):
    url = rehearsal_url()
    folder = Path(baseline_dir)
    card = json.loads((folder / CARD).read_text())
    # The publisher stops if the stored run is no longer the exported one.
    os.environ['LP_EXPECTED_PUBLICATION_BASELINE'] = card['run_id']
    os.environ['SUPABASE_DB_URL'] = url  # the publisher reads this name; it is set only from the LP address
    src = Path(code_root).resolve() / 'services/lp/src'
    sys.path.insert(0, str(src))
    import psycopg
    guard_psycopg(psycopg)
    power = account_power(psycopg, url)
    if power['can_write']:
        print('::warning::the rehearsal account could write (' + str(power['tables_it_can_change'])
              + ' tables, superuser ' + str(power['superuser']).lower() + '); the connection guard is the only wall')
    publisher = importlib.import_module('publish_lp_programs')
    if hasattr(publisher, 'datetime'):
        publisher.datetime = _fixed_clock(publisher.datetime, card['clock'])
    seen = {}
    real_read = publisher.read_exported_baseline

    def read_exported_baseline(*args, **kwargs):
        value = real_read(*args, **kwargs)
        if value is None:
            raise RehearsalRefused('the exported baseline was not reused (the stored state changed or the file differs)')
        seen['reused'] = True
        return value

    publisher.read_exported_baseline = read_exported_baseline
    real_prepare = publisher.prepare

    def prepare(current, report, **kwargs):
        seen['baseline'] = current
        return real_prepare(current, report, **kwargs)

    def stop_before_save(report, data, pages, revision, institution, *args, **kwargs):
        raise Captured(data, pages, report)

    block_writes(publisher)
    publisher.prepare = prepare
    publisher.publish_prepared = stop_before_save
    argv = ['publish_lp_programs.py']
    for flag, name in INPUT_FILES.items():
        path = Path(inputs) / name
        if flag == '--collection' and not path.is_file():
            raise SystemExit(f'missing {name}')
        argv += [flag, str(path)]
    argv += ['--reuse-baseline', str(folder / BASELINE), str(folder / REVISION)]
    sys.argv = argv
    try:
        publisher.main()
    except Captured as captured:
        if not seen.get('reused'):
            raise RehearsalRefused('the exported baseline was not reused')
        summary = summarize(captured.data, captured.pages, captured.report, seen.get('baseline'), label, card)
        summary['db_account'] = power
        return summary
    raise RehearsalRefused('the publisher finished without reaching the save; nothing to compare')


def compare(a, b, expected_events=None, context_programs=None):
    ids = set(a['program_sha256']) | set(b['program_sha256'])
    differ = sorted(i for i in ids if a['program_sha256'].get(i) != b['program_sha256'].get(i))
    pages = set(a['page_sha256']) | set(b['page_sha256'])
    a_fields = (a.get('against_stored') or {}).get('changed_fields', {})
    b_fields = (b.get('against_stored') or {}).get('changed_fields', {})
    return {
        'a': a['label'], 'b': b['label'],
        'programs': [a['programs'], b['programs']],
        'only_in_a': sorted(set(a['program_sha256']) - set(b['program_sha256'])),
        'only_in_b': sorted(set(b['program_sha256']) - set(a['program_sha256'])),
        'programs_differ': differ,
        'fields_changed_against_stored': {i: {'a': a_fields.get(i, []), 'b': b_fields.get(i, [])}
                                          for i in sorted(set(a_fields) | set(b_fields)) if a_fields.get(i) != b_fields.get(i)},
        'pages_differ': sorted(p for p in pages if a['page_sha256'].get(p) != b['page_sha256'].get(p)),
        'kept_previous': [a['kept_previous'], b['kept_previous']],
        'holds': {'a': a['holds'], 'b': b['holds']} if a['holds'] != b['holds'] else 'same',
        'db_account': [a.get('db_account'), b.get('db_account')],
        **_details(a, b, differ, expected_events, context_programs),
        'data_keys': {'only_in_a': sorted(set(a['data_keys']) - set(b['data_keys'])),
                      'only_in_b': sorted(set(b['data_keys']) - set(a['data_keys']))},
    }


def _lost_in(fields, stored, field):
    """Whether main lost a stored value (events are judged one by one in _details)."""
    return fields.get(field, _sha(None)) in EMPTY


EXPECTED_EVENTS_KIND = 'lp_rehearsal_expected_events_v1'


def load_expected_events(path):
    """{program id: set of event fingerprints} a branch is expected to add, written down before the run."""
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('kind') != EXPECTED_EVENTS_KIND or not isinstance(data.get('events'), dict):
        raise RehearsalRefused('unexpected expected-events file')
    return {str(pid): {_sha(e) for e in events} for pid, events in data['events'].items()}


def load_context_programs(path):
    """The programs whose rows of public_notice_context may differ, written down before the run
    (notice_context_programs in the expected-events file; none when it is absent)."""
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('kind') != EXPECTED_EVENTS_KIND:
        raise RehearsalRefused('unexpected expected-events file')
    programs = data.get('notice_context_programs', [])
    if not isinstance(programs, list) or not all(isinstance(p, str) and p for p in programs):
        raise RehearsalRefused('unexpected expected-events file')
    return set(programs)


def invented_events(a, b, expected=None):
    """Events the branch has that neither the stored state nor main has, per program. A program in
    `expected` passes only when those events are exactly its expected events (less any already there)."""
    expected = expected or {}
    found, refused = {}, {}
    stored_all = b.get('stored_event_sha256', {})
    for pid, events in b.get('event_sha256', {}).items():
        known = set(stored_all.get(pid, [])) | set(a.get('event_sha256', {}).get(pid, []))
        new = set(events) - known
        want = expected.get(pid, set()) - known
        if new or want:
            found[pid] = len(new)
            if new != want:
                refused[pid] = {'new': len(new), 'expected': len(want), 'matching': len(new & want)}
    for pid in set(expected) - set(b.get('event_sha256', {})):
        refused[pid] = {'new': 0, 'expected': len(expected[pid]), 'matching': 0}
    return found, refused


def _details(a, b, differ, expected_events=None, context_programs=None):
    af, bf = a.get('program_fields', {}), b.get('program_fields', {})
    stored = b.get('stored_fields', {})
    field_diffs, time_only = {}, []
    for pid in differ:
        if pid in af and pid in bf:
            fields = sorted(f for f in set(af[pid]) | set(bf[pid]) if af[pid].get(f) != bf[pid].get(f))
            if fields and set(fields) <= set(TIME_ONLY_FIELDS):
                time_only.append(pid)
            else:
                field_diffs[pid] = fields
    touched = set(differ)
    pages = set(a.get('page_sha256', {})) | set(b.get('page_sha256', {}))
    pages_differ = sorted(p for p in pages if a.get('page_sha256', {}).get(p) != b.get('page_sha256', {}).get(p))
    unrelated = [p for p in pages_differ if not (set(a.get('page_programs', {}).get(p, []))
                                                 | set(b.get('page_programs', {}).get(p, []))) & touched]
    keys = set(a.get('data_key_sha256', {})) | set(b.get('data_key_sha256', {}))
    keys_differ = sorted(k for k in keys if a.get('data_key_sha256', {}).get(k) != b.get('data_key_sha256', {}).get(k))
    # public_notice_context is derived from the programs: it may differ only row by row, each
    # differing row belonging to a program written down before the run that differs too.
    rows_differ = context_rows_differ(a, b) if NOTICE_CONTEXT in keys_differ else {}
    allowed = set(context_programs or ()) & set(differ)
    rows_unexpected = sorted(k for k, owners in rows_differ.items() if '' in owners or not set(owners) <= allowed)
    context_ok = NOTICE_CONTEXT in keys_differ and bool(rows_differ) and not rows_unexpected
    unexpected_keys = [k for k in keys_differ if k not in EXPECTED_DATA_CHANGES and not (k == NOTICE_CONTEXT and context_ok)]
    kept = []
    for item in b.get('kept_previous', []):
        pid = item.get('program_id') or item.get('id')
        fields = item.get('lost') or ([item['field']] if item.get('field') else [])
        main_fields, new_fields, was = af.get(pid, {}), bf.get(pid, {}), stored.get(pid, {})
        if item.get('state') == 'emptied':
            # The branch empties an old deadline on purpose: stored had it, the branch has none.
            checks = [(was.get(f, _sha(None)) not in EMPTY, new_fields.get(f, _sha(None)) in EMPTY) for f in fields]
        else:
            main_events = set(a.get('event_sha256', {}).get(pid, []))
            stored_events = set(b.get('stored_event_sha256', {}).get(pid, []))
            branch_events = set(b.get('event_sha256', {}).get(pid, []))
            checks = []
            for f in fields:
                if f in ('result_events', 'events'):
                    # Allowed only when main dropped a stored event; every event main has that the stored
                    # state lacks (a new result, a replacement) must be in the branch too, or the kept
                    # old event would hide the news.
                    checks.append((bool(stored_events - main_events),
                                   stored_events <= branch_events and (main_events - stored_events) <= branch_events
                                   and branch_events <= stored_events | main_events))
                else:
                    checks.append((_lost_in(main_fields, was, f), new_fields.get(f) == was.get(f)))
        kept.append({'program_id': pid, 'group': item.get('group'), 'state': item.get('state'), 'fields': fields,
                     'main_lost': all(c[0] for c in checks) if checks else False,
                     'branch_kept_stored': all(c[1] for c in checks) if checks else False,
                     'valid': bool(checks) and all(c[0] and c[1] for c in checks)})
    b_stored = b.get('against_stored') or {}
    invented, refused_events = invented_events(a, b, expected_events)
    verdict = {
        'no_invented_event': not refused_events,
        'same_baseline': a.get('baseline') is not None and a.get('baseline') == b.get('baseline'),
        'nothing_only_in_main': not (set(a['program_sha256']) - set(b['program_sha256'])),
        'nothing_removed_by_branch': not b_stored.get('removed'),
        'no_new_program_in_branch': not [p for p in b_stored.get('added', []) if p not in a['program_sha256']],
        'no_unrelated_page': not unrelated,
        'no_unexpected_data_key': not unexpected_keys,
        'same_notices': a.get('notices_in_collection') == b.get('notices_in_collection'),
        'every_kept_fact_was_lost_by_main': all(k['valid'] for k in kept),
    }
    return {'program_field_diffs': field_diffs, 'checked_at_only': sorted(time_only),
            'pages_unrelated': unrelated, 'data_keys_differ': keys_differ,
            'data_keys_unexpected': unexpected_keys,
            'notice_context_rows_differ': rows_differ, 'notice_context_rows_unexpected': rows_unexpected,
            'invented_events': invented, 'invented_events_refused': refused_events,
            'kept_check': kept, 'judge': [a.get('judge', 0), b.get('judge', 0)],
            'notices_in_collection': [a.get('notices_in_collection'), b.get('notices_in_collection')],
            'baseline': a.get('baseline'), 'verdict': verdict, 'passed': all(verdict.values())}


def markdown(diff, a, b):
    lines = [f"## LP rehearsal (nothing saved): {diff['a']} vs {diff['b']}", '',
             f"- programs: {diff['programs'][0]} / {diff['programs'][1]}",
             f"- only in {diff['a']}: {len(diff['only_in_a'])}, only in {diff['b']}: {len(diff['only_in_b'])}",
             f"- programs that differ: {len(diff['programs_differ'])}",
             f"- pages that differ: {len(diff['pages_differ'])}",
             f"- kept previous value: {len(diff['kept_previous'][0])} / {len(diff['kept_previous'][1])}",
             f"- holds: {'same' if diff['holds'] == 'same' else 'differ'}",
             f"- programs differing only in checked_at: {len(diff.get('checked_at_only', []))}",
             f"- pages that differ without a differing program on them: {len(diff.get('pages_unrelated', []))}",
             f"- data keys that differ: {', '.join(diff.get('data_keys_differ', [])) or 'none'}",
             f"- public_notice_context rows that differ: {len(diff.get('notice_context_rows_differ', {}))}, "
             f"not of a written-down program: {len(diff.get('notice_context_rows_unexpected', []))}",
             f"- 판단 필요: {diff.get('judge', [0, 0])[0]} / {diff.get('judge', [0, 0])[1]}",
             f"- notices in the collection: {diff.get('notices_in_collection')}",
             f"- events only the branch has: {sum(diff.get('invented_events', {}).values())} in "
             f"{len(diff.get('invented_events', {}))} programs, refused {len(diff.get('invented_events_refused', {}))}"]
    base = diff.get('baseline') or {}
    lines.append(f"- stored state: run {base.get('run_id')}, {base.get('programs')} programs, "
                 f"programs {str(base.get('programs_sha256'))[:12]}, clock {base.get('clock')}")
    for name, ok in (diff.get('verdict') or {}).items():
        lines.append(f"- check {name}: {'pass' if ok else '**fail**'}")
    if 'passed' in diff:
        lines.append(f"- **{'all checks pass' if diff['passed'] else 'a check failed: stop'}**")
    for side in (a, b):
        stored = side.get('against_stored') or {}
        lines.append(f"- {side['label']} against the stored state: {len(stored.get('added', []))} added, "
                     f"{len(stored.get('removed', []))} removed, {len(stored.get('changed_fields', {}))} changed")
        account = side.get('db_account') or {}
        lines.append(f"- {side['label']} database account: "
                     + ('**could write**' if account.get('can_write') else 'read only' if account else 'not checked')
                     + (f" (tables it may change {account.get('tables_it_can_change')}, superuser "
                        f"{str(account.get('superuser')).lower()}, row security bypass {str(account.get('bypass_rls')).lower()}, "
                        f"default read only {account.get('default_read_only')})" if account else ''))
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='mode', required=True)
    base = sub.add_parser('baseline')
    base.add_argument('--code-root', required=True)
    base.add_argument('--out-dir', required=True, type=Path)
    base.add_argument('--expected-run', required=True)
    base.add_argument('--expected-programs', required=True, type=int)
    base.add_argument('--expected-sha256', required=True)
    base.add_argument('--verify-only', action='store_true')
    run = sub.add_parser('run')
    run.add_argument('--baseline-dir', required=True)
    run.add_argument('--code-root', required=True)
    run.add_argument('--inputs', required=True)
    run.add_argument('--label', required=True)
    run.add_argument('--output', type=Path, required=True)
    cmp = sub.add_parser('compare')
    cmp.add_argument('a', type=Path)
    cmp.add_argument('b', type=Path)
    cmp.add_argument('--output', type=Path, required=True)
    cmp.add_argument('--markdown', type=Path)
    cmp.add_argument('--input-card', type=Path)
    cmp.add_argument('--expected-events', type=Path, help='events the branch is expected to add (written before the run)')
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except RehearsalRefused as refused:
        print(f'::error::rehearsal stopped: {refused}')  # the tool's own sentences, never database text
        return 2
    except Exception as error:  # noqa: BLE001 - only the kind: a database error can name the server
        print(f'::error::rehearsal failed: {type(error).__name__}')
        return 2


def _run(args):
    if args.mode == 'baseline':
        expected = {'run_id': args.expected_run, 'programs': args.expected_programs, 'programs_sha256': args.expected_sha256}
        if args.verify_only:
            card = json.loads((args.out_dir / CARD).read_text())
            if {k: card[k] for k in expected} != expected:
                raise RehearsalRefused('the card is not the expected stored state')
            verify_baseline(card)
            print(json.dumps({'stored_state_unchanged': True, 'run_id': card['run_id'], 'programs': card['programs']}))
            return 0
        card = take_baseline(args.code_root, args.out_dir, expected)
        print(json.dumps({k: card[k] for k in ('run_id', 'programs', 'clock')}))
        return 0
    if args.mode == 'run':
        summary = rehearse(args.code_root, args.inputs, args.label, args.baseline_dir)
        args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True))
        print(json.dumps({'label': summary['label'], 'programs': summary['programs'], 'pages': summary['pages']}))
        return 0
    a, b = json.loads(args.a.read_text()), json.loads(args.b.read_text())
    expected = load_expected_events(args.expected_events) if args.expected_events else None
    context = load_context_programs(args.expected_events) if args.expected_events else None
    diff = compare(a, b, expected, context)
    if args.expected_events:
        diff['expected_events_sha256'] = hashlib.sha256(args.expected_events.read_bytes()).hexdigest()
    if args.input_card:
        diff['input'] = json.loads(args.input_card.read_text())
    args.output.write_text(json.dumps(diff, ensure_ascii=False, indent=1, sort_keys=True))
    if args.markdown:
        args.markdown.write_text(markdown(diff, a, b))
    return 0 if diff['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
