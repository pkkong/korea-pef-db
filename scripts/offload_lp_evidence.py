#!/usr/bin/env python3
"""Move LP raw evidence copies out of Supabase into sealed release assets (S-2 B).

``lp_program_private.documents`` stores raw official responses (body and
attachment bytes, listing/detail HTML) next to the readable text. This tool
keeps the text, SHA-256 values, request URLs and observation times in the
database and moves the raw copies to the ``lp-evidence-archive`` release,
sealed with the existing S-2 key (``services/lp/src/lp_evidence_offload.py``).

Stages, each a separate mode:
  evidence-inspect  sizes, candidates, expected savings and the VACUUM FULL plan
                    (read only, no GitHub call)
  evidence-offload  upload sealed bundles, download them again, decrypt and
                    compare every document; the database is not changed
  evidence-purge    only with --confirm-purge: replace verified rows by their
                    skeleton in small batches, re-reading every written row
  evidence-verify   decrypt every bundle and every database skeleton
  evidence-restore  put originals back for offloaded rows (rollback)
  vacuum-full       manual only, with --vacuum-table and --confirm-vacuum: rewrite one
                    LP private table to return freed space to the disk

No mode deletes a database row, a release asset or a published page. Space is
returned only by the separate, explicit vacuum-full mode.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.archive_lp_collection_reports import LOCK, MaintenanceError, cleanup_stage, connect, inspect  # noqa: E402
from scripts import offload_lp_collection_reports as reports  # noqa: E402
from services.lp.src import lp_evidence_offload as ev  # noqa: E402
from services.lp.src import lp_report_offload as off  # noqa: E402

DOC_TABLE = 'lp_program_private.documents'
VACUUM_TABLES = ('lp_program_private.documents', 'lp_program_private.collection_runs',
                 'lp_program_private.program_state')
FETCH_CHUNK = 8
MAX_ROWS = 20000
RELEASE_NAME, RELEASE_BODY = ev.RELEASE_NAME, ev.RELEASE_BODY
_ASSET = re.compile(r'(evidence-[0-9a-f]{12}-[0-9a-f]{8})-([0-9a-f]{16})\.bin')
_FIELDS_SQL = "ARRAY['attachment_proofs','detail_proof','discovery_provenance','attachment_bytes']"


def release_store(tag=ev.RELEASE_TAG):
    return ev.release_store(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_TOKEN'], tag)


def _session(conn, timeout='300s', read_only=True):
    if read_only:
        conn.execute('SET TRANSACTION READ ONLY')
    conn.execute(f"SET LOCAL statement_timeout='{timeout}'")
    conn.execute("SET LOCAL lock_timeout='5s'")


# Database access is kept in these small functions so tests can replace them.

def candidate_keys():
    with connect() as conn:
        _session(conn)
        rows = conn.execute(
            f'SELECT source_url,content_hash FROM {DOC_TABLE} WHERE NOT (document ? %s) '
            f'AND document ?| {_FIELDS_SQL} ORDER BY source_url,content_hash LIMIT %s',
            (ev.MARKER, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise MaintenanceError('Evidence inventory exceeds bounded size')
    return [(row[0], row[1]) for row in rows]


def offloaded_keys():
    with connect() as conn:
        _session(conn)
        rows = conn.execute(
            f"SELECT source_url,content_hash,document->{ev.MARKER!r}->>'asset_name' FROM {DOC_TABLE} "
            'WHERE document ? %s ORDER BY 3,1,2 LIMIT %s', (ev.MARKER, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise MaintenanceError('Offloaded evidence inventory exceeds bounded size')
    return [(row[0], row[1]) for row in rows]


def fetch_rows(keys):
    """{(url, hash): (xmin, document)} for at most FETCH_CHUNK keys."""
    if not keys:
        return {}
    if len(keys) > FETCH_CHUNK:
        raise MaintenanceError('Document fetch exceeds bounded batch')
    with connect() as conn:
        _session(conn, '120s')
        rows = conn.execute(
            f'SELECT d.source_url,d.content_hash,d.xmin::text,d.document FROM {DOC_TABLE} d '
            'JOIN unnest(%s::text[],%s::text[]) AS k(u,h) ON d.source_url=k.u AND d.content_hash=k.h',
            ([k[0] for k in keys], [k[1] for k in keys])).fetchall()
    return {(row[0], row[1]): (row[2], row[3]) for row in rows}


def replace_document(identity, revision, document, *, offloaded):
    """Compare-and-set one row; ``offloaded`` is the state the row must be in now."""
    encoded = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    guard = 'document ? %s' if offloaded else 'NOT (document ? %s)'
    with connect() as conn:
        reports.recovery_write(conn)
        cleanup_stage('evidence_row_update')
        _session(conn, '60s', read_only=False)
        row = conn.execute(
            f'UPDATE {DOC_TABLE} SET document=%s::jsonb WHERE source_url=%s AND content_hash=%s '
            f'AND xmin::text=%s AND {guard} RETURNING document',
            (encoded, identity[0], identity[1], revision, ev.MARKER)).fetchone()
    return None if row is None else row[0]


def load_key(key_id=None):
    if key_id is None:
        return reports.ensure_key(create=False)
    return reports.load_key(key_id)


def public_state():
    snapshot = inspect()
    return {'published': snapshot['published'], 'reviews': snapshot['reviews']}


# Release side.

def list_assets(store, release_id):
    assets, page = [], 1
    while page <= 50:
        batch = store._json('GET', f'/repos/{store.repository}/releases/{release_id}/assets?per_page=100&page={page}')
        if not isinstance(batch, list):
            raise MaintenanceError('Unexpected evidence asset listing')
        assets += [a for a in batch if isinstance(a, dict) and isinstance(a.get('name'), str)]
        if len(batch) < 100:
            return assets
        page += 1
    raise MaintenanceError('Evidence asset listing exceeds bounded size')




_descriptor_name = ev.descriptor_name


def archive_index(store, release_id, key):
    """Open every complete bundle once.

    Returns (index, invalid, metas): index maps (url, hash) to the archived
    document SHA-256 and its bundle meta. A bundle counts only when both its
    sealed asset and its descriptor exist and every check passes; a broken or
    half-uploaded bundle is reported and ignored, so its documents are offloaded
    again into a new bundle and never purged on its strength.
    """
    assets = {a['name']: a for a in list_assets(store, release_id)}
    index, invalid, metas = {}, [], {}
    for name in sorted(assets):
        match = _ASSET.fullmatch(name)
        if not match:
            continue
        bundle = match.group(1)
        try:
            side = assets.get(_descriptor_name(name))
            if not side or type(side.get('size')) is not int or not 0 < side['size'] <= off.MAX_CONTROL_BYTES:
                raise ev.EvidenceError('bundle descriptor missing')
            descriptor = json.loads(store.download(side['id'], side['size']))
            if not isinstance(descriptor, dict) or set(descriptor) != {
                    'version', 'codec', 'key_id', 'raw_sha256', 'raw_bytes', 'blob_sha256', 'blob_bytes',
                    'asset_name', 'documents'} or descriptor['version'] != 1 or descriptor['codec'] != off.CODEC:
                raise ev.EvidenceError('invalid bundle descriptor')
            if descriptor['asset_name'] != name or descriptor['raw_sha256'][:16] != match.group(2) \
                    or assets[name].get('size') != descriptor['blob_bytes']:
                raise ev.EvidenceError('bundle descriptor does not match its asset')
            if descriptor['key_id'] != off.key_id(key):
                raise ev.EvidenceError('bundle sealed with another key')
            blob = store.download(assets[name]['id'], descriptor['blob_bytes'])
            documents = ev.open_bundle(bundle, blob, descriptor, key)
            if descriptor['documents'] != len(documents):
                raise ev.EvidenceError('bundle document count mismatch')
        except (ev.EvidenceError, off.OffloadError, ValueError) as error:
            invalid.append({'asset': name, 'reason': str(error)})
            continue
        meta = {k: descriptor[k] for k in ('key_id', 'raw_sha256', 'raw_bytes', 'blob_sha256', 'blob_bytes', 'asset_name')}
        meta['bundle_id'] = bundle
        metas[name] = dict(meta, asset_id=assets[name]['id'])
        for identity, document in documents.items():
            index.setdefault(identity, {'document_sha256': ev._sha(ev.canonical(document)), 'meta': meta})
    return index, invalid, metas


def _candidates(index=None):
    """Yield (identity, revision, document, saving) for originals worth moving."""
    keys = candidate_keys()
    for start in range(0, len(keys), FETCH_CHUNK):
        chunk = keys[start:start + FETCH_CHUNK]
        rows = fetch_rows(chunk)
        for identity in chunk:
            if identity not in rows:
                continue
            revision, document = rows[identity]
            if ev.is_offloaded(document):
                continue
            saving = ev.saving_bytes(document)
            if saving < ev.MIN_SAVING_BYTES:
                continue
            yield identity, revision, document, saving


def _upload_bundle(store, release_id, key, entries):
    try:
        descriptor = ev.upload_bundle(store, release_id, key, entries, os.urandom(4).hex())
    except ev.EvidenceError as error:
        raise MaintenanceError(f'{error}; nothing purged') from None
    return {'asset_name': descriptor['asset_name'], 'documents': len(entries), 'raw_bytes': descriptor['raw_bytes'],
            'asset_bytes': descriptor['blob_bytes']}


def offload(store, *, limit=5):
    """Upload sealed bundles for originals not yet in a verified bundle. No DB write."""
    if type(limit) is not int or not 1 <= limit <= 40:
        raise MaintenanceError('Evidence offload must upload one to forty bundles')
    key = load_key()
    release_id = store.ensure_release()['id']
    index, invalid, _ = archive_index(store, release_id, key)
    uploaded, pending, pending_bytes, skipped = [], [], 0, 0
    for identity, _, document, _ in _candidates():
        if len(uploaded) >= limit:
            break
        archived = index.get(identity)
        if archived and archived['document_sha256'] == ev._sha(ev.canonical(document)):
            skipped += 1
            continue
        pending.append({'source_url': identity[0], 'content_hash': identity[1], 'document': document})
        pending_bytes += len(ev.canonical(document))
        if pending_bytes >= ev.BUNDLE_RAW_LIMIT:
            uploaded.append(_upload_bundle(store, release_id, key, pending))
            print(json.dumps({'lp_evidence_progress': uploaded[-1]}), file=sys.stderr, flush=True)
            pending, pending_bytes = [], 0
    if pending and len(uploaded) < limit:
        uploaded.append(_upload_bundle(store, release_id, key, pending))
    return {'uploaded': uploaded, 'already_archived': skipped, 'invalid_assets': invalid,
            'more_remaining': len(uploaded) >= limit}


def purge(store, *, limit=20, confirm=False):
    """Replace verified originals by their skeleton, one compare-and-set row at a time."""
    if confirm is not True:
        raise MaintenanceError('Evidence purge needs --confirm-purge; nothing changed')
    if type(limit) is not int or not 1 <= limit <= 100:
        raise MaintenanceError('Evidence purge batch must contain one to one hundred rows')
    cleanup_stage('load_key')
    key = load_key()
    cleanup_stage('archive_index')
    release_id = store.ensure_release()['id']
    index, invalid, _ = archive_index(store, release_id, key)
    cleanup_stage('public_state_before')
    before = public_state()
    cleanup_stage('read_candidates')
    purged, not_archived, changed, saved = [], 0, 0, 0
    for identity, revision, document, saving in _candidates():
        if len(purged) >= limit:
            break
        archived = index.get(identity)
        raw = ev.canonical(document)
        if not archived or archived['document_sha256'] != ev._sha(raw):
            not_archived += 1
            continue
        skeleton = ev.make_skeleton(document, source_url=identity[0], content_hash=identity[1],
                                    descriptor=archived['meta'], repository=store.repository,
                                    bundle=archived['meta']['bundle_id'])
        written = replace_document(identity, revision, skeleton, offloaded=False)
        cleanup_stage('readback_check')
        if written is None:
            changed += 1
            continue
        try:
            if ev.canonical(written) != ev.canonical(skeleton):
                raise ev.EvidenceError('stored skeleton differs from the written one')
            ev.restore_original(written, {identity: document})
        except ev.EvidenceError:
            current = fetch_rows([identity]).get(identity)
            if current and replace_document(identity, current[0], document, offloaded=True) is None:
                raise MaintenanceError('Skeleton check failed and the original could not be put back') from None
            raise MaintenanceError('Skeleton check failed; original put back') from None
        purged.append({'source_url': identity[0], 'content_hash': identity[1], 'saved_bytes': saving})
        saved += saving
        cleanup_stage('read_candidates')
    cleanup_stage('public_state_after')
    after = public_state()
    if before != after:
        raise MaintenanceError('Public state or review decisions changed during purge')
    return {'purged': purged, 'saved_plain_bytes': saved, 'not_archived': not_archived, 'changed_skipped': changed,
            'invalid_assets': invalid, 'note': 'Disk space returns only after an explicit VACUUM FULL.'}


def _hydrator(store, metas, key):
    """Download by asset id from the verified base release, or from a monthly
    publication release (listed once per tag) for skeletons written at publish."""
    listings = {}

    def download(meta):
        if meta['repository'] != store.repository:
            raise ev.EvidenceError('evidence asset points at another repository')
        if meta['release_tag'] == store.release_tag:
            located = metas.get(meta['asset_name'])
            if not located:
                raise ev.EvidenceError('evidence asset is not in the verified release')
            return store.download(located['asset_id'], meta['blob_bytes'])
        tag = meta['release_tag']
        if tag not in listings:
            other = tag_store(store, tag)
            listings[tag] = (other, {a['name']: a for a in list_assets(other, existing_release_id(other))})
        other, assets = listings[tag]
        asset = assets.get(meta['asset_name'])
        if not asset:
            raise ev.EvidenceError('evidence asset is missing from its monthly release')
        return other.download(asset['id'], meta['blob_bytes'])
    return download


def existing_release_id(store):
    """Release id of an existing tag; never creates a release while reading."""
    status, _, raw = store._call('GET', f'{off.API}/repos/{store.repository}/releases/tags/{store.release_tag}')
    release = json.loads(raw) if status == 200 else None
    if not isinstance(release, dict) or type(release.get('id')) is not int:
        raise ev.EvidenceError(f'evidence release {store.release_tag} is unavailable (HTTP {status})')
    return release['id']


def tag_store(store, tag):
    return ev.release_store(store.repository, store._token, tag, transport=store._transport)


def verify(store):
    key = load_key()
    release_id = store.ensure_release()['id']
    index, invalid, metas = archive_index(store, release_id, key)
    checked = 0
    keys = offloaded_keys()
    for start in range(0, len(keys), FETCH_CHUNK):
        rows = fetch_rows(keys[start:start + FETCH_CHUNK])
        skeletons = [document for _, document in rows.values()]
        ev.hydrate_documents(None, skeletons, download=_hydrator(store, metas, key), key_loader=lambda _: key)
        checked += len(skeletons)
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'bundles': len(metas),
            'archived_documents': len(index), 'database_skeletons_checked': checked, 'invalid_assets': invalid}


def restore(store, *, limit=100, source_url=None):
    """Put originals back (rollback). Rows changed meanwhile are left untouched."""
    if type(limit) is not int or not 1 <= limit <= 2000:
        raise MaintenanceError('Evidence restore must cover one to two thousand rows')
    key = load_key()
    release_id = store.ensure_release()['id']
    _, invalid, metas = archive_index(store, release_id, key)
    keys = [k for k in offloaded_keys() if source_url is None or k[0] == source_url][:limit]
    restored, changed = 0, 0
    for start in range(0, len(keys), FETCH_CHUNK):
        rows = fetch_rows(keys[start:start + FETCH_CHUNK])
        for identity, (revision, skeleton) in rows.items():
            original, = ev.hydrate_documents(None, [skeleton], download=_hydrator(store, metas, key),
                                             key_loader=lambda _: key)
            written = replace_document(identity, revision, original, offloaded=True)
            if written is None:
                changed += 1
            elif ev.canonical(written) != ev.canonical(original):
                raise MaintenanceError('Restored document differs from the archived original')
            else:
                restored += 1
    return {'restored': restored, 'changed_skipped': changed, 'invalid_assets': invalid}


EVIDENCE_SQL = f"""
SELECT count(*),
       count(*) FILTER (WHERE document ? %(m)s),
       COALESCE(sum(pg_column_size(document)),0),
       COALESCE(sum(pg_column_size(document)) FILTER (WHERE NOT document ? %(m)s AND document ?| {_FIELDS_SQL}),0),
       COALESCE(sum(CASE WHEN NOT document ? %(m)s AND document ?| {_FIELDS_SQL} THEN
           pg_column_size(document)::numeric
           * (COALESCE(pg_column_size(document->'attachment_proofs'),0)
              + COALESCE(pg_column_size(document->'detail_proof'),0)
              + COALESCE(pg_column_size(document->'discovery_provenance'),0)
              + COALESCE(pg_column_size(document->'attachment_bytes'),0))
           / GREATEST(octet_length(document::text),1) END),0),
       count(*) FILTER (WHERE NOT document ? %(m)s AND document ?| {_FIELDS_SQL})
FROM {DOC_TABLE}
"""
TABLE_SQL = """
SELECT pg_total_relation_size(%(t)s::regclass), pg_indexes_size(%(t)s::regclass), pg_relation_size(%(t)s::regclass)
"""


def _live_bytes(conn, table):
    alias = 'r'
    return int(conn.execute(f'SELECT COALESCE(sum(pg_column_size({alias}.*)),0) FROM {table} {alias}').fetchone()[0])


def vacuum_plan(tables, database_bytes):
    """Order VACUUM FULL so each table needs the least free disk first.

    VACUUM FULL writes a complete new copy (rows kept + indexes) before the old
    files are dropped, so the free disk it needs is about the size that remains.
    """
    plan = []
    for table, sizes in tables.items():
        remain = max(0, sizes['live_after_bytes']) + sizes['index_bytes']
        plan.append({'table': table, 'total_bytes': sizes['total_bytes'], 'needs_free_disk_bytes': int(remain * 1.1),
                     'frees_bytes': max(0, sizes['total_bytes'] - remain)})
    plan.sort(key=lambda step: (step['needs_free_disk_bytes'], -step['frees_bytes']))
    return {'order': plan, 'database_bytes': database_bytes,
            'database_bytes_after': database_bytes - sum(step['frees_bytes'] for step in plan),
            'free_disk_note': 'Free disk is not visible from SQL. Check the Supabase disk page, then run each '
                              'step only when its needs_free_disk_bytes fits; run VACUUM FULL one table at a time.'}


def inspect_evidence(keep=3):
    """Read-only sizes, expected savings of plan A (reports) and B (evidence), VACUUM order."""
    reports_view = inspect(keep)
    movable_reports = sum(row['stored_bytes'] for row in reports_view['rows']
                          if row['run_id'] in set(reports_view['candidate_runs']))
    with connect() as conn:
        _session(conn, '300s')
        total, offloaded, stored, candidate_stored, saving, candidates = conn.execute(
            EVIDENCE_SQL, {'m': ev.MARKER}).fetchone()
        tables = {}
        for table in VACUUM_TABLES:
            total_bytes, index_bytes, heap_bytes = conn.execute(TABLE_SQL, {'t': table}).fetchone()
            tables[table] = {'total_bytes': int(total_bytes), 'index_bytes': int(index_bytes),
                             'heap_bytes': int(heap_bytes), 'live_bytes': _live_bytes(conn, table)}
        database_bytes = int(conn.execute('SELECT pg_database_size(current_database())').fetchone()[0])
        has_key = conn.execute('SELECT to_regclass(%s) IS NOT NULL', (reports.KEY_TABLE,)).fetchone()[0]
    saving = int(saving)
    tables[DOC_TABLE]['live_after_bytes'] = tables[DOC_TABLE]['live_bytes'] - saving
    tables['lp_program_private.collection_runs']['live_after_bytes'] = \
        tables['lp_program_private.collection_runs']['live_bytes'] - movable_reports
    tables['lp_program_private.program_state']['live_after_bytes'] = tables['lp_program_private.program_state']['live_bytes']
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'database_bytes': database_bytes,
            'offload_key_present': bool(has_key),
            'evidence': {'documents': int(total), 'already_offloaded': int(offloaded), 'candidates': int(candidates),
                         'stored_bytes': int(stored), 'candidate_stored_bytes': int(candidate_stored),
                         'expected_saving_bytes': saving,
                         'estimate_note': 'Stored size times the share of raw evidence in each document; '
                                          'rows saving under 16 KiB are skipped at purge time.'},
            'reports_plan_a': {'movable_runs': reports_view['candidate_runs'], 'movable_stored_bytes': movable_reports,
                               'protected_runs': reports_view['protected_runs']},
            'tables': tables, 'vacuum': vacuum_plan(tables, database_bytes)}


def table_counts(conn, table):
    total, rows = conn.execute(f'SELECT pg_total_relation_size(%s::regclass),(SELECT count(*) FROM {table})',
                               (table,)).fetchone()
    return int(total), int(rows)


def vacuum_full(table, *, confirm=False):
    """VACUUM (FULL, ANALYZE) one allowed table under the publication lock.

    It rewrites the table, so the disk must have room for what remains (see
    evidence-inspect's vacuum order). Row counts and the public state must be
    the same afterwards.
    """
    if table not in VACUUM_TABLES:
        raise MaintenanceError('VACUUM FULL is limited to the LP private evidence tables')
    if confirm is not True:
        raise MaintenanceError('VACUUM FULL needs --confirm-vacuum; nothing changed')
    before_state = public_state()
    with connect(session=True, autocommit=True) as conn:
        reports.recovery_session(conn)
        cleanup_stage('vacuum_full')
        conn.execute("SET lock_timeout='5s'")
        conn.execute("SET statement_timeout='1200s'")
        if not conn.execute('SELECT pg_try_advisory_lock(%s)', (LOCK,)).fetchone()[0]:
            raise MaintenanceError('LP publication or review is active; VACUUM FULL skipped')
        try:
            before_bytes, before_rows = table_counts(conn, table)
            print(json.dumps({'maintenance_stage': 'vacuum_full', 'table': table, 'bytes': before_bytes}),
                  file=sys.stderr, flush=True)
            conn.execute(f'VACUUM (FULL, ANALYZE) {table}')
            after_bytes, after_rows = table_counts(conn, table)
            database_bytes = int(conn.execute('SELECT pg_database_size(current_database())').fetchone()[0])
        finally:
            conn.execute('SELECT pg_advisory_unlock(%s)', (LOCK,))
    if after_rows != before_rows or public_state() != before_state:
        raise MaintenanceError('Rows or public state changed around VACUUM FULL')
    return {'table': table, 'rows': after_rows, 'bytes_before': before_bytes, 'bytes_after': after_bytes,
            'freed_bytes': before_bytes - after_bytes, 'database_bytes_after': database_bytes}


MODES = ('evidence-inspect', 'evidence-offload', 'evidence-purge', 'evidence-verify', 'evidence-restore', 'vacuum-full')


def run(mode, *, limit=None, confirm_purge=False, source_url=None, keep=3, vacuum_table=None, confirm_vacuum=False):
    if mode == 'evidence-inspect':
        return inspect_evidence(keep)
    if mode == 'vacuum-full':
        return vacuum_full(vacuum_table, confirm=confirm_vacuum)
    store = release_store()
    if mode == 'evidence-offload':
        return offload(store, limit=limit or 5)
    if mode == 'evidence-purge':
        return purge(store, limit=limit or 20, confirm=confirm_purge)
    if mode == 'evidence-verify':
        return verify(store)
    if mode == 'evidence-restore':
        return restore(store, limit=limit or 100, source_url=source_url)
    raise MaintenanceError('Unknown evidence mode')
