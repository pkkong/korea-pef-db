"""Run the LP publication on stored collection files without saving anything, and compare.

    rehearse_lp_publication.py run --code-root DIR --inputs DIR --label NAME --output SUMMARY.json
        imports the publisher of the checkout at DIR (main, or a branch under review), runs
        its own main() on the collection files in --inputs and stops at the save: the save
        function is replaced by one that only captures what would have been stored. Every
        database connection opened anywhere in the process goes through a guard that
        allows only reads, each inside a READ ONLY transaction.

    rehearse_lp_publication.py compare A.json B.json --output DIFF.json --markdown DIFF.md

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
                          r'CALL|DO|LOCK|COMMENT|REFRESH|REINDEX|CLUSTER|nextval|setval|pg_notify|lo_\w+|dblink\w*)\b', re.I)


class RehearsalRefused(RuntimeError):
    """A statement or connection the rehearsal does not allow."""


class Captured(Exception):
    def __init__(self, data, pages, report):
        super().__init__('captured before save')
        self.data, self.pages, self.report = data, pages, report


def _strip_literals(sql):
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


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
        bare = _strip_literals(text)
        if not _ALLOWED.match(bare) or _WRITE_WORDS.search(bare):
            raise RehearsalRefused('rehearsal sends reads only')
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


def summarize(data, pages, report, baseline=None, label=''):
    programs = {p['id']: p for p in data.get('programs', []) if isinstance(p, dict) and 'id' in p}
    before = {p['id']: p for p in (baseline or {}).get('programs', []) if isinstance(p, dict) and 'id' in p}
    changed = {}
    for pid, program in programs.items():
        if pid in before:
            fields = sorted(k for k in set(program) | set(before[pid]) if _sha(program.get(k)) != _sha(before[pid].get(k)))
            if fields:
                changed[pid] = fields
    kept = [{k: str(item.get(k)) for k in ('program_id', 'id', 'field', 'since') if item.get(k) is not None}
            for item in data.get('kept_previous_facts', []) or [] if isinstance(item, dict)]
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
    }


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


def rehearse(code_root, inputs, label):
    src = Path(code_root).resolve() / 'services/lp/src'
    sys.path.insert(0, str(src))
    import psycopg
    guard_psycopg(psycopg)
    publisher = importlib.import_module('publish_lp_programs')
    seen = {}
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
    sys.argv = argv
    try:
        publisher.main()
    except Captured as captured:
        return summarize(captured.data, captured.pages, captured.report, seen.get('baseline'), label)
    raise RehearsalRefused('the publisher finished without reaching the save; nothing to compare')


def compare(a, b):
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
        'data_keys': {'only_in_a': sorted(set(a['data_keys']) - set(b['data_keys'])),
                      'only_in_b': sorted(set(b['data_keys']) - set(a['data_keys']))},
    }


def markdown(diff, a, b):
    lines = [f"## LP rehearsal (nothing saved): {diff['a']} vs {diff['b']}", '',
             f"- programs: {diff['programs'][0]} / {diff['programs'][1]}",
             f"- only in {diff['a']}: {len(diff['only_in_a'])}, only in {diff['b']}: {len(diff['only_in_b'])}",
             f"- programs that differ: {len(diff['programs_differ'])}",
             f"- pages that differ: {len(diff['pages_differ'])}",
             f"- kept previous value: {len(diff['kept_previous'][0])} / {len(diff['kept_previous'][1])}",
             f"- holds: {'same' if diff['holds'] == 'same' else 'differ'}"]
    for side in (a, b):
        stored = side.get('against_stored') or {}
        lines.append(f"- {side['label']} against the stored state: {len(stored.get('added', []))} added, "
                     f"{len(stored.get('removed', []))} removed, {len(stored.get('changed_fields', {}))} changed")
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='mode', required=True)
    run = sub.add_parser('run')
    run.add_argument('--code-root', required=True)
    run.add_argument('--inputs', required=True)
    run.add_argument('--label', required=True)
    run.add_argument('--output', type=Path, required=True)
    cmp = sub.add_parser('compare')
    cmp.add_argument('a', type=Path)
    cmp.add_argument('b', type=Path)
    cmp.add_argument('--output', type=Path, required=True)
    cmp.add_argument('--markdown', type=Path)
    args = parser.parse_args(argv)
    if args.mode == 'run':
        summary = rehearse(args.code_root, args.inputs, args.label)
        args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True))
        print(json.dumps({'label': summary['label'], 'programs': summary['programs'], 'pages': summary['pages']}))
        return 0
    a, b = json.loads(args.a.read_text()), json.loads(args.b.read_text())
    diff = compare(a, b)
    args.output.write_text(json.dumps(diff, ensure_ascii=False, indent=1, sort_keys=True))
    if args.markdown:
        args.markdown.write_text(markdown(diff, a, b))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
