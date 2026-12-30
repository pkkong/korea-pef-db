"""Sealed copy of the stored LP state taken just before each save, and the manual restore.

Before a collection replaces ``lp_program_private.program_state`` (one row, no history),
the row it replaces (data with its evidence payload, pages, run id, updated time) is
sealed with the existing offload key (AES-256-GCM, ``lp_report_offload.seal``) and put
on the ``lp-state-snapshots`` release of the public repository. The copy is downloaded
again and opened before the save goes on; without a verified copy the daily collection
does not save (the previous stored state stays). Only the newest ``KEEP`` copies stay:
older assets of this one release are deleted, nothing else.

``restore`` puts one copy back. It runs only by hand: the operator gives the copy's
asset name, the fingerprint of the state now stored (``fingerprint``; shown by the
restore tool's read-only mode) and a confirmation word. Under the publisher's lock it
checks that fingerprint, replaces the row in one transaction, reads it back and
compares it with the copy.

The database work goes through a small table object (``read`` / ``replace``) so the
whole path is proven against an in-memory table in the tests; the real one is SQL.
"""
from __future__ import annotations

import hashlib
import json
import re

try:
    from . import lp_report_offload as off
except ImportError:  # the publisher runs with services/lp/src as its import root
    import lp_report_offload as off

KIND = 'lp_state_snapshot_v1'
RELEASE_TAG = 'lp-state-snapshots'
RELEASE_NAME = 'LP stored state snapshots (encrypted)'
RELEASE_BODY = ('Encrypted copies of the LP stored state, each taken just before a save replaced it '
                '(AES-256-GCM). Not readable without the key held in the private LP database. '
                'The newest seven are kept for a manual restore.')
KEEP = 7
CONFIRM = 'restore-lp-state'
PUBLISHER_LOCK = 728160921
_ASSET = re.compile(r'state-([A-Za-z0-9_-]{1,100})-([0-9a-f]{16})\.(bin|json)')


class SnapshotError(ValueError):
    """Sanitized failure: no key, storage reply or state content in the message."""


def fingerprint(data, pages, run_id):
    """Fingerprint of a stored state: the same value from the table and from a copy."""
    try:
        raw = off.canonical({'data': data, 'pages': pages, 'run_id': run_id})
    except off.OffloadError:
        raise SnapshotError('state is not canonical JSON') from None
    return hashlib.sha256(raw).hexdigest()


def _name(run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', run_id):
        raise SnapshotError('invalid stored run id')
    return f'state-{run_id}'


def _document(row):
    data, pages, run_id, updated_at = row
    return {'kind': KIND, 'run_id': run_id, 'updated_at': str(updated_at), 'data': data, 'pages': pages,
            'fingerprint': fingerprint(data, pages, run_id)}


def take(row, store, key, keep=KEEP):
    """Seal ``row`` (data, pages, run_id, updated_at), upload, read back and open it.

    Returns the copy's description; raises SnapshotError when any step fails."""
    document = _document(row)
    name = _name(document['run_id'])
    try:
        blob, descriptor = off.seal(name, document, key)
        release = store.ensure_release()
        asset_id = store.upload(release['id'], descriptor['asset_name'], blob)
        # The description (sizes, checksums, key id; nothing secret) opens the copy later.
        store.upload(release['id'], descriptor['asset_name'][:-len('.bin')] + '.json',
                     json.dumps(descriptor, sort_keys=True).encode())
        back = store.download(asset_id, len(blob))
        if off.open_blob(name, back, descriptor, key)['fingerprint'] != document['fingerprint']:
            raise SnapshotError('state copy differs after reading it back')
    except off.OffloadError as error:
        raise SnapshotError(f'state copy failed: {error}') from None
    removed = prune(store, release['id'], keep)
    return {'asset_name': descriptor['asset_name'], 'asset_id': asset_id, 'blob_bytes': descriptor['blob_bytes'],
            'raw_bytes': descriptor['raw_bytes'], 'run_id': document['run_id'], 'updated_at': document['updated_at'],
            'fingerprint': document['fingerprint'], 'pruned': removed}


def list_copies(store, release_id):
    """Copies on the snapshot release, newest first: [{'id','name','run_id','created_at','size'}]."""
    copies, page = [], 1
    while page <= 10:
        assets = store._json('GET', f'/repos/{store.repository}/releases/{release_id}/assets?per_page=100&page={page}')
        if not isinstance(assets, list):
            raise SnapshotError('unexpected asset listing')
        for asset in assets:
            match = _ASSET.fullmatch(str(asset.get('name') or '')) if isinstance(asset, dict) else None
            if match and type(asset.get('id')) is int:
                copies.append({'id': asset['id'], 'name': asset['name'], 'run_id': match.group(1),
                               'created_at': str(asset.get('created_at') or ''), 'size': asset.get('size')})
        if len(assets) < 100:
            break
        page += 1
    return sorted(copies, key=lambda c: (c['created_at'], c['id']), reverse=True)


def prune(store, release_id, keep=KEEP):
    """Delete the copies older than the newest ``keep`` on this release only."""
    if store.release_tag != RELEASE_TAG or type(keep) is not int or keep < 2:
        raise SnapshotError('prune applies only to the snapshot release, keeping at least two')
    removed = []
    copies = list_copies(store, release_id)
    for copy in [c for c in copies if c['name'].endswith('.bin')][keep:]:
        stem = copy['name'][:-len('.bin')]
        for asset in [c for c in copies if c['name'] in (stem + '.bin', stem + '.json')]:
            status, _, _ = store._call('DELETE', f'{off.API}/repos/{store.repository}/releases/assets/{asset["id"]}')
            if status != 204:
                raise SnapshotError(f'old copy could not be removed (HTTP {status})')
        removed.append(copy['name'])
    return removed


def open_copy(store, asset_name, key):
    """Download and open one copy by name; returns the snapshot document."""
    match = _ASSET.fullmatch(asset_name or '')
    if not match or match.group(3) != 'bin':
        raise SnapshotError('not a state copy name')
    release = store.ensure_release()
    asset = store.find_asset(release['id'], asset_name)
    described = store.find_asset(release['id'], asset_name[:-len('.bin')] + '.json')
    if not asset or not described or type(asset.get('size')) is not int or type(described.get('size')) is not int:
        raise SnapshotError('state copy or its description not found')
    try:
        descriptor = json.loads(store.download(described['id'], described['size']))
        if not isinstance(descriptor, dict) or descriptor.get('asset_name') != asset_name:
            raise SnapshotError('state copy description does not match its name')
        name = f'state-{match.group(1)}'
        copy = off.open_blob(name, store.download(asset['id'], asset['size']), descriptor, key)
    except (off.OffloadError, ValueError, KeyError) as error:
        raise SnapshotError(f'state copy could not be opened: {type(error).__name__}') from None
    if (not isinstance(copy, dict) or copy.get('kind') != KIND or copy.get('run_id') != match.group(1)
            or fingerprint(copy['data'], copy['pages'], copy['run_id']) != copy.get('fingerprint')):
        raise SnapshotError('state copy content does not match its name or fingerprint')
    return copy


class SqlStateTable:
    """program_state id=1 through one psycopg connection inside the caller's transaction."""

    def __init__(self, conn, read_packed_state):
        self.conn, self._read = conn, read_packed_state

    def lock(self):
        self.conn.execute('SELECT pg_advisory_xact_lock(%s)', (PUBLISHER_LOCK,))

    def read(self):
        """(data, pages, run_id, updated_at) or None; evidence verified against the database."""
        return self._read(self.conn, ('pages', 'run_id', 'updated_at'), verify_stored=True)

    def replace(self, data, pages, run_id, expected_run_id):
        import json as _json
        data_json = _json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        pages_json = _json.dumps(pages, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        self.conn.execute('CREATE TEMP TABLE lp_state_restore_parts '
                          '(part smallint,seq integer,payload text NOT NULL,PRIMARY KEY(part,seq)) ON COMMIT DROP')
        for field, payload in enumerate((data_json, pages_json)):
            encoded = payload.encode('utf-8')
            seq, offset = 0, 0
            while offset < len(encoded):
                end = min(offset + 1024 * 1024, len(encoded))
                while end < len(encoded) and (encoded[end] & 0xC0) == 0x80:
                    end -= 1
                self.conn.execute('INSERT INTO pg_temp.lp_state_restore_parts(part,seq,payload) VALUES (%s,%s,%s)',
                                  (field, seq, encoded[offset:end].decode('utf-8')))
                seq, offset = seq + 1, end
        changed = self.conn.execute(
            "WITH reassembled AS (SELECT part,string_agg(payload,'' ORDER BY seq)::jsonb AS document "
            'FROM pg_temp.lp_state_restore_parts GROUP BY part) '
            'UPDATE lp_program_private.program_state SET data=(SELECT document FROM reassembled WHERE part=0),'
            'pages=(SELECT document FROM reassembled WHERE part=1),run_id=%s,updated_at=now() '
            'WHERE id=1 AND run_id=%s', (run_id, expected_run_id)).rowcount
        if changed != 1:
            raise SnapshotError('stored state changed before the restore; nothing replaced')


def current(table):
    """Read-only view for the operator: run id, updated time and fingerprint of the stored state."""
    row = table.read()
    if row is None:
        raise SnapshotError('no stored state')
    data, pages, run_id, updated_at = row
    return {'run_id': run_id, 'updated_at': str(updated_at), 'fingerprint': fingerprint(data, pages, run_id)}


def restore(table, copy, *, expect_fingerprint, confirm):
    """Replace the stored state with ``copy`` (an opened snapshot document) in the caller's
    transaction: lock, check the current fingerprint, replace, read back, compare."""
    if confirm != CONFIRM:
        raise SnapshotError(f'confirmation word must be {CONFIRM}')
    if not isinstance(expect_fingerprint, str) or not re.fullmatch('[0-9a-f]{64}', expect_fingerprint):
        raise SnapshotError('expected fingerprint of the stored state is required')
    table.lock()
    before = current(table)
    if before['fingerprint'] != expect_fingerprint:
        raise SnapshotError('stored state is not the one named; nothing replaced')
    if before['fingerprint'] == copy['fingerprint']:
        raise SnapshotError('stored state already equals this copy; nothing replaced')
    table.replace(copy['data'], copy['pages'], copy['run_id'], before['run_id'])
    after = current(table)
    if after['fingerprint'] != copy['fingerprint']:
        raise SnapshotError('read-back differs from the copy; the transaction must not commit')
    return {'replaced': before, 'restored': after}
