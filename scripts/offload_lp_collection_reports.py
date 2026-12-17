#!/usr/bin/env python3
"""Move old LP collection reports out of Supabase into encrypted release assets.

S-2 (user decision 2026-12-04): old private report archives may move to a free
store, keeping only a locator and hashes in Supabase. The repository is public,
so reports are sealed (AES-256-GCM) with a key held only in the private LP
database before upload, read back, decrypted and hash-checked before the
database row is replaced by a small locator. Protected rows (latest reports and
the published run) are never moved. This script never deletes a release asset,
a report row, a review decision or a published page. Only ``purge-storage``
deletes Supabase Storage archive objects, and only for reports already moved to
verified release assets (see that function).

Modes:
  inspect          sizes and candidates (read only)
  offload          full JSONB reports still in the database -> release assets
  offload-storage  reports archived in Supabase Storage -> release assets
                   (Storage objects are kept; deleting them is purge-storage)
  purge-storage    re-verify offloaded reports, then delete their Storage objects
                   and chunks no remaining Storage archive references
  verify           download, decrypt and hash-check every offloaded report
  restore          put one offloaded report (exact --run-id) back into the database
  evidence-*       raw evidence copies of source documents (scripts/offload_lp_evidence.py);
                   evidence-purge changes rows only with --confirm-purge
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.archive_lp_collection_reports import (  # noqa: E402
    LOCK, TABLE, MIN_REPORT_BYTES, MaintenanceError, connect, readonly, inspect, protected_runs, read_report,
    READONLY_RECOVERY, CLEANUP_STAGE, cleanup_stage)
from services.lp.src import lp_report_offload as off  # noqa: E402

KEY_TABLE = 'lp_program_private.report_offload_keys'
KEY_DDL = (
    f'CREATE TABLE IF NOT EXISTS {KEY_TABLE} ('
    'key_id text PRIMARY KEY, key_material bytea NOT NULL CHECK (octet_length(key_material)=32), '
    'created_at timestamptz NOT NULL DEFAULT now())',
    f'ALTER TABLE {KEY_TABLE} ENABLE ROW LEVEL SECURITY',
    f'REVOKE ALL ON {KEY_TABLE} FROM PUBLIC',
)


def ensure_key(create=True):
    """Return the single offload key, creating and committing it before any upload."""
    with connect() as conn:
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("SET LOCAL statement_timeout='15s'")
        conn.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
        exists = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (KEY_TABLE,)).fetchone()[0]
        if not exists:
            if not create:
                raise MaintenanceError('Offload key table is missing')
            for statement in KEY_DDL:
                conn.execute(statement)
            for role in ('anon', 'authenticated'):
                if conn.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (role,)).fetchone():
                    conn.execute(f'REVOKE ALL ON {KEY_TABLE} FROM {role}')
        rows = conn.execute(f'SELECT key_id,key_material FROM {KEY_TABLE} ORDER BY created_at').fetchall()
        if len(rows) > 1:
            raise MaintenanceError('More than one offload key; refusing to choose')
        if rows:
            key = bytes(rows[0][1])
            if off.key_id(key) != rows[0][0]:
                raise MaintenanceError('Stored offload key does not match its id')
            return key
        if not create:
            raise MaintenanceError('Offload key is missing')
        key = off.new_key()
        conn.execute(f'INSERT INTO {KEY_TABLE}(key_id,key_material) VALUES (%s,%s)', (off.key_id(key), key))
    return key


def load_key(expected_id):
    with connect() as conn:
        readonly(conn)
        row = conn.execute(f'SELECT key_material FROM {KEY_TABLE} WHERE key_id=%s', (expected_id,)).fetchone()
    if not row:
        raise MaintenanceError('Offload key for this report is missing')
    key = bytes(row[0])
    if off.key_id(key) != expected_id:
        raise MaintenanceError('Stored offload key does not match its id')
    return key


def storage_archived_runs(keep=3):
    with connect() as conn:
        readonly(conn)
        protected = protected_runs(conn, keep)
        rows = conn.execute(
            f"SELECT run_id FROM {TABLE} WHERE CASE WHEN pg_column_size(report)<=%s THEN report ? '_lp_report_archive' ELSE false END "
            'ORDER BY collected_at,run_id LIMIT 5001', (MIN_REPORT_BYTES,)).fetchall()
    if len(rows) > 5000:
        raise MaintenanceError('Archive inventory exceeds bounded size')
    return [row[0] for row in rows if row[0] not in protected]


def offloaded_rows():
    with connect() as conn:
        readonly(conn)
        rows = conn.execute(
            f"SELECT run_id,report FROM {TABLE} WHERE CASE WHEN pg_column_size(report)<=%s THEN report ? %s ELSE false END "
            'ORDER BY collected_at,run_id LIMIT 5001', (MIN_REPORT_BYTES, off.MARKER)).fetchall()
    if len(rows) > 5000:
        raise MaintenanceError('Offload inventory exceeds bounded size')
    return rows


# Supabase switches a Free Plan database to read-only (default_transaction_read_only=on)
# once it exceeds 500 MB. Its documented way out is to override read-only for the
# cleanup session only. These cleanup modes may do that with --readonly-recovery;
# collection and publication never do.
RECOVERY_MODES = ('offload', 'evidence-purge', 'vacuum-full')
_recovery = READONLY_RECOVERY  # one shared dict, whichever copy of this file runs


def enable_readonly_recovery(mode):
    if mode not in RECOVERY_MODES:
        raise MaintenanceError('Read-only recovery is limited to offload, evidence-purge and vacuum-full')
    _recovery['enabled'] = True
    print(json.dumps({'readonly_recovery': 'enabled', 'mode': mode}), file=sys.stderr, flush=True)


def recovery_write(conn):
    """First statement of a cleanup write transaction on the transaction pooler.

    Session settings do not survive a transaction-mode pooler, so each write
    transaction overrides read-only for itself.
    """
    if _recovery['enabled']:
        cleanup_stage('set_transaction_read_write')
        conn.execute('SET TRANSACTION READ WRITE')


def recovery_session(conn):
    """Override read-only for a dedicated session (session pooler, autocommit)."""
    if _recovery['enabled']:
        cleanup_stage('set_session_read_write')
        conn.execute('SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE')


def replace_row(run_id, revision, new_report, keep=3, *, allow_protected=False):
    encoded = json.dumps(new_report, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    with connect() as conn:
        recovery_write(conn)
        cleanup_stage('report_row_update')
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("SET LOCAL statement_timeout='120s'")
        conn.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
        if not allow_protected and run_id in protected_runs(conn, keep):
            return 'protected'
        row = conn.execute(f'UPDATE {TABLE} SET report=%s::jsonb WHERE run_id=%s AND xmin::text=%s RETURNING run_id',
                           (encoded, run_id, revision)).fetchone()
        return 'offloaded' if row else 'changed'


def offload_one(release_store, release_id, key, run_id, report, revision, keep=3):
    blob, descriptor = off.seal(run_id, report, key)
    asset_id = release_store.upload(release_id, descriptor['asset_name'], blob)
    readback = release_store.download(asset_id, descriptor['blob_bytes'])
    restored = off.open_blob(run_id, readback, descriptor, key)
    if off.canonical(restored) != off.canonical(report):
        raise MaintenanceError('Read-back report differs from the source report')
    stub = off.make_stub(run_id, {k: v for k, v in descriptor.items()},
                         repository=release_store.repository, asset_id=asset_id)
    status = replace_row(run_id, revision, stub, keep)
    return {'run_id': run_id, 'status': status, 'raw_bytes': descriptor['raw_bytes'],
            'asset_bytes': descriptor['blob_bytes'], 'asset_id': asset_id}


def offload(release_store, *, source='database', keep=3, limit=10, archive_store=None):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise MaintenanceError('Offload batch must contain one to fifty reports')
    before = inspect(keep)
    candidates = before['candidate_runs'] if source == 'database' else storage_archived_runs(keep)
    key = ensure_key(create=True)
    release_id = release_store.ensure_release()['id']
    results = []
    for run_id in candidates[:limit]:
        report, revision = read_report(run_id)
        if off.is_offload_stub(report):
            continue
        if source == 'storage':
            from services.lp.src.lp_report_archive import is_archive_stub, validate_locator
            if not is_archive_stub(report):
                continue
            descriptor = validate_locator(report, run_id)
            report_body = archive_store.restore(report)
            if off._sha(off.canonical(report_body)) != descriptor['raw_sha256']:
                raise MaintenanceError('Storage archive differs from its locator')
        else:
            from services.lp.src.lp_report_archive import is_archive_stub
            if is_archive_stub(report):
                continue
            report_body = report
        result = offload_one(release_store, release_id, key, run_id, report_body, revision, keep)
        results.append(result)
        print(json.dumps({'lp_offload_progress': result}), file=sys.stderr, flush=True)
    after = inspect(keep)
    if before['published'] != after['published'] or before['reviews'] != after['reviews']:
        raise MaintenanceError('Public state or review decisions changed during offload')
    return {'before': before, 'after': after, 'source': source, 'results': results}


def verify(release_store, *, limit=200):
    rows = offloaded_rows()
    if len(rows) > limit:
        raise MaintenanceError('Increase the bounded verification limit to cover all offloaded reports')
    keys, results = {}, []
    for run_id, stub in rows:
        meta = off.validate_stub(stub, run_id)
        if meta['repository'] != release_store.repository:
            raise MaintenanceError('Offloaded report points at another repository')
        key = keys.get(meta['key_id']) or keys.setdefault(meta['key_id'], load_key(meta['key_id']))
        off.open_blob(run_id, release_store.download(meta['asset_id'], meta['blob_bytes']), meta, key)
        results.append({'run_id': run_id, 'raw_bytes': meta['raw_bytes'], 'asset_id': meta['asset_id']})
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'verified': results}


MAINTAIN_WORKFLOW = 'maintain-lp-report-storage.yml'
_STORAGE_LIST_SQL = ('SELECT name,COALESCE(CASE WHEN metadata->>\'size\' ~ \'^[0-9]+$\' '
                     'THEN (metadata->>\'size\')::bigint END,0) FROM storage.objects '
                     'WHERE bucket_id=%s ORDER BY name LIMIT 200001')


def storage_objects(bucket):
    with connect() as conn:
        readonly(conn)
        rows = conn.execute(_STORAGE_LIST_SQL, (bucket,)).fetchall()
    if len(rows) > 200000:
        raise MaintenanceError('Storage inventory exceeds bounded size')
    return {row[0]: int(row[1]) for row in rows}


def archive_stub_rows():
    with connect() as conn:
        readonly(conn)
        rows = conn.execute(
            f"SELECT run_id,report FROM {TABLE} WHERE CASE WHEN pg_column_size(report)<=%s THEN report ? '_lp_report_archive' ELSE false END "
            'ORDER BY collected_at,run_id LIMIT 5001', (MIN_REPORT_BYTES,)).fetchall()
    if len(rows) > 5000:
        raise MaintenanceError('Archive inventory exceeds bounded size')
    return rows


def storage_maintenance_busy(release_store):
    """True when a Storage archive run could be writing or reusing chunks right now."""
    for status in ('in_progress', 'queued', 'waiting', 'pending', 'requested'):
        runs = release_store._json('GET', f'/repos/{release_store.repository}/actions/workflows/'
                                   f'{MAINTAIN_WORKFLOW}/runs?status={status}&per_page=5')
        if not isinstance(runs, dict) or type(runs.get('total_count')) is not int:
            raise MaintenanceError('Could not confirm that Storage maintenance is idle')
        if runs['total_count']:
            return True
    return False


def purge_storage(release_store, archive_store, *, limit=50):
    """Delete Storage copies of reports that already live in verified release assets.

    Order: refuse while Storage maintenance runs; collect every object the remaining
    Storage archive locators need (manifests and chunks); for at most ``limit``
    offloaded runs, download and decrypt the release asset and compare hashes, then
    delete only that run's ``runs/<id>/`` objects. Unreferenced ``chunks/`` are
    deleted only once no unverified offloaded run still has Storage objects, so a
    bad asset never loses its last copy. Objects with unknown names are kept.
    """
    from services.lp.src.lp_report_archive import BUCKET, validate_locator
    if type(limit) is not int or not 1 <= limit <= 200:
        raise MaintenanceError('Purge batch must contain one to two hundred reports')
    if storage_maintenance_busy(release_store):
        raise MaintenanceError('Storage maintenance is running; nothing deleted')
    before = inspect()
    objects = storage_objects(BUCKET)
    archived = archive_stub_rows()
    archived_ids = {run_id for run_id, _ in archived}
    referenced = set()
    for run_id, stub in archived:
        validate_locator(stub, run_id)
        referenced |= archive_store.referenced_objects(stub)
    missing = sorted(path for path in referenced if path not in objects)
    if missing:
        raise MaintenanceError(f'{len(missing)} referenced Storage archive objects are already missing; nothing deleted')
    offloaded = dict(offloaded_rows())
    by_run = {}
    for name in objects:
        parts = name.split('/')
        if len(parts) == 3 and parts[0] == 'runs' and parts[1] in offloaded and parts[1] not in archived_ids \
                and name not in referenced:
            by_run.setdefault(parts[1], []).append(name)
    keys, verified, deleted_runs, freed = {}, [], 0, 0
    for run_id in sorted(by_run)[:limit]:
        meta = off.validate_stub(offloaded[run_id], run_id)
        if meta['repository'] != release_store.repository:
            raise MaintenanceError('Offloaded report points at another repository')
        key = keys.get(meta['key_id']) or keys.setdefault(meta['key_id'], load_key(meta['key_id']))
        off.open_blob(run_id, release_store.download(meta['asset_id'], meta['blob_bytes']), meta, key)
        deleted_runs += archive_store.delete_objects(by_run[run_id])
        freed += sum(objects[name] for name in by_run[run_id])
        verified.append(run_id)
        print(json.dumps({'lp_purge_progress': {'run_id': run_id, 'objects': len(by_run[run_id])}}),
              file=sys.stderr, flush=True)
    remaining_runs = sorted(set(by_run) - set(verified))
    orphan_chunks = sorted(name for name in objects if name.startswith('chunks/') and name not in referenced)
    deleted_chunks = 0
    if not remaining_runs and orphan_chunks:
        if storage_maintenance_busy(release_store):
            raise MaintenanceError('Storage maintenance started; run objects deleted, chunks kept')
        deleted_chunks = archive_store.delete_objects(orphan_chunks)
        freed += sum(objects[name] for name in orphan_chunks)
    after_objects = storage_objects(BUCKET)
    lost = sorted(path for path in referenced if path not in after_objects)
    if lost:
        raise MaintenanceError(f'{len(lost)} referenced Storage archive objects disappeared during purge')
    after = inspect()
    if before['published'] != after['published'] or before['reviews'] != after['reviews']:
        raise MaintenanceError('Public state or review decisions changed during purge')
    unknown = sum(1 for name in after_objects if not name.startswith(('runs/', 'chunks/')))
    return {'verified_runs': verified, 'remaining_runs': len(remaining_runs), 'deleted_run_objects': deleted_runs,
            'deleted_chunks': deleted_chunks, 'kept_referenced_objects': len(referenced),
            'kept_unknown_objects': unknown, 'freed_bytes': freed,
            'bucket_bytes_before': sum(objects.values()), 'bucket_bytes_after': sum(after_objects.values()),
            'storage_bytes_after': after['storage_bytes']}


def restore(release_store, run_id):
    before = inspect()
    stub, revision = read_report(run_id)
    meta = off.validate_stub(stub, run_id)
    report = off.open_blob(run_id, release_store.download(meta['asset_id'], meta['blob_bytes']), meta,
                           load_key(meta['key_id']))
    status = replace_row(run_id, revision, report, allow_protected=True)
    if status != 'offloaded':
        raise MaintenanceError('Locator changed before restoration; no report overwritten')
    after = inspect()
    if before['published'] != after['published'] or before['reviews'] != after['reviews']:
        raise MaintenanceError('Public state or review decisions changed during restoration')
    return {'restored_run_id': run_id, 'raw_bytes': meta['raw_bytes']}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--mode', choices=['inspect', 'offload', 'offload-storage', 'purge-storage', 'verify', 'restore',
                                           'evidence-inspect', 'evidence-offload', 'evidence-purge', 'evidence-verify',
                                           'evidence-restore', 'vacuum-full'], default='inspect')
    parser.add_argument('--keep', type=int, default=3)
    parser.add_argument('--limit', type=int, default=10)
    parser.add_argument('--run-id')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--confirm-purge', action='store_true',
                        help='Required by evidence-purge; without it nothing is changed')
    parser.add_argument('--source-url', help='evidence-restore only: restore one source URL')
    parser.add_argument('--vacuum-table', help='vacuum-full only: one LP private table')
    parser.add_argument('--confirm-vacuum', action='store_true', help='Required by vacuum-full')
    parser.add_argument('--readonly-recovery', action='store_true',
                        help='offload, evidence-purge and vacuum-full only: override Supabase read-only mode '
                             'for this cleanup session')
    args = parser.parse_args()
    try:
        if args.readonly_recovery:
            enable_readonly_recovery(args.mode)
        if args.mode.startswith('evidence-') or args.mode == 'vacuum-full':
            from scripts import offload_lp_evidence as evidence
            result = evidence.run(args.mode, limit=args.limit, confirm_purge=args.confirm_purge,
                                  source_url=args.source_url, keep=args.keep, vacuum_table=args.vacuum_table,
                                  confirm_vacuum=args.confirm_vacuum)
        elif args.mode == 'inspect':
            result = inspect(args.keep)
            result['offloaded_runs'] = [row[0] for row in offloaded_rows()]
        else:
            store = off.ReleaseStore(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_TOKEN'])
            if args.mode == 'offload':
                result = offload(store, source='database', keep=args.keep, limit=args.limit)
            elif args.mode == 'offload-storage':
                from services.lp.src.lp_report_archive import ArchiveStore
                archive_store = ArchiveStore(os.environ['SUPABASE_URL'], os.environ['SUPABASE_SERVICE_ROLE_KEY'],
                                             cache_bytes=64 * 1024 * 1024)
                result = offload(store, source='storage', keep=args.keep, limit=args.limit, archive_store=archive_store)
            elif args.mode == 'purge-storage':
                from services.lp.src.lp_report_archive import ArchiveStore
                archive_store = ArchiveStore(os.environ['SUPABASE_URL'], os.environ['SUPABASE_SERVICE_ROLE_KEY'])
                result = purge_storage(store, archive_store, limit=args.limit)
            elif args.mode == 'verify':
                result = verify(store, limit=max(args.limit, 200))
            else:
                if not args.run_id:
                    raise MaintenanceError('Restore requires an exact run ID')
                result = restore(store, args.run_id)
        output = {'mode': args.mode, 'status': 'ok', **result}
    except Exception as error:
        output = {'mode': args.mode, 'status': 'error', 'error_type': type(error).__name__,
                  'stage': CLEANUP_STAGE['name'], 'readonly_recovery': READONLY_RECOVERY['enabled']}
        if isinstance(getattr(error, 'sqlstate', None), str):
            output['sqlstate'] = error.sqlstate
        if isinstance(error, (MaintenanceError, off.OffloadError)) or type(error).__name__ in ('ArchiveError', 'EvidenceError'):
            output['reason'] = str(error)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(output, ensure_ascii=False, default=str))
        print(json.dumps(output, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from None
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(output, ensure_ascii=False, default=str))
    print(json.dumps(output, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
