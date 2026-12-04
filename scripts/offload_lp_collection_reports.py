#!/usr/bin/env python3
"""Move old LP collection reports out of Supabase into encrypted release assets.

S-2 (user decision 2026-12-04): old private report archives may move to a free
store, keeping only a locator and hashes in Supabase. The repository is public,
so reports are sealed (AES-256-GCM) with a key held only in the private LP
database before upload, read back, decrypted and hash-checked before the
database row is replaced by a small locator. Protected rows (latest reports and
the published run) are never moved. This script never deletes a Storage object,
a release asset, a report row, a review decision or a published page.

Modes:
  inspect          sizes and candidates (read only)
  offload          full JSONB reports still in the database -> release assets
  offload-storage  reports archived in Supabase Storage -> release assets
                   (Storage objects are kept; deleting them is a later, separate step)
  verify           download, decrypt and hash-check every offloaded report
  restore          put one offloaded report (exact --run-id) back into the database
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
    LOCK, TABLE, MIN_REPORT_BYTES, MaintenanceError, connect, readonly, inspect, protected_runs, read_report)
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


def replace_row(run_id, revision, new_report, keep=3, *, allow_protected=False):
    encoded = json.dumps(new_report, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    with connect() as conn:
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
    parser.add_argument('--mode', choices=['inspect', 'offload', 'offload-storage', 'verify', 'restore'], default='inspect')
    parser.add_argument('--keep', type=int, default=3)
    parser.add_argument('--limit', type=int, default=10)
    parser.add_argument('--run-id')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        if args.mode == 'inspect':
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
            elif args.mode == 'verify':
                result = verify(store, limit=max(args.limit, 200))
            else:
                if not args.run_id:
                    raise MaintenanceError('Restore requires an exact run ID')
                result = restore(store, args.run_id)
        output = {'mode': args.mode, 'status': 'ok', **result}
    except Exception as error:
        output = {'mode': args.mode, 'status': 'error', 'error_type': type(error).__name__}
        if isinstance(error, (MaintenanceError, off.OffloadError)) or type(error).__name__ == 'ArchiveError':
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
