"""Transactionally retain official evidence and publish validated LP pages."""
import argparse
import copy
import hashlib
import json
import os
import re
import tempfile
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from lp_program_service import build, validate
from kgrowth_program_review import link_suggestions, reviewed_programs
from lp_review_decisions import apply_decisions
from collect_ktcu_program import project as project_ktcu, link_suggestions as suggest_ktcu, discovery_candidates as discover_ktcu
from collect_koreapost_program import project as project_post, _suggestions as suggest_post, discovery_candidates as discover_post
from collect_kexim_programs import project as project_kexim, link_suggestions as suggest_kexim, discovery_candidates as discover_kexim
from lp_notice_triage import assess_candidates
from lp_notice_terms import project_discovered
from lp_joint_terms import discovered_joint_terms
from kgrowth_notice_terms import discovery as discover_growth_terms
from lp_shared_notice_catalog import update_shared_catalog
from discover_lp_original_boards import reuse_native_originals
from lp_notice_publication import publish_basic_notices
from collect_lp_institution_boards import update_catalog as update_institution_catalog
from lp_history_notices import update_catalog as update_history_catalog
from lp_program_aliases import update_aliases, alias_pages, load_seeds as load_alias_seeds
import lp_program_withdrawals as withdrawals
import lp_credit_programs as credit_programs
import lp_program_term_reviews as term_reviews
import lp_program_deadline_reviews as deadline_reviews
import lp_program_official_result_reviews as official_results
import lp_fact_guard as fact_guard
import lp_board_shrink as board_shrink
from lp_state_storage import CACHE_ENV, last_cache_event, load_cache_cipher, pack_state, read_packed_state, remember_evidence, unpack_state

ROOT = Path(__file__).resolve().parents[3]


def clean_database_text(value):
    """Keep evidence boundaries while removing characters JSONB cannot store.

    Apply to both current and incoming evidence so older collector artifacts
    can be replayed safely. Literal backslash-u sequences remain literal.
    """
    if isinstance(value, str):
        return value.replace('\x00', ' ')
    if isinstance(value, list):
        return [clean_database_text(item) for item in value]
    if isinstance(value, dict):
        if any('\x00' in key for key in value):
            raise ValueError('Invalid NUL character in evidence field name')
        return {key: clean_database_text(item) for key, item in value.items()}
    return value


def document_hash(document):
    # Each run keeps the full retrieval proof, but a new observation timestamp
    # or changed listing snapshot is not a changed notice body/attachment.
    def durable(value):
        if isinstance(value,dict):
            return {key:durable(item) for key,item in value.items() if key not in ('checked_at','discovery_provenance')}
        if isinstance(value,list):return [durable(item) for item in value]
        return value
    content = durable(document)
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def document_rows(report, data):
    """Unique (url, content_hash, document) rows a publication retains."""
    docs = report.get('notices', []) + data.get('priority_notices', []) + data.get('supporting_notices', []) + data.get('shared_notices', []) + data.get('institution_notices', []) + data.get('history_notices', [])
    docs += [original for notice in data.get('shared_notices', []) for original in notice.get('original_notices', [])]
    rows, seen = [], set()
    for doc in docs:
        digest = document_hash(doc)
        key = (doc['url'], digest)
        if key not in seen:
            seen.add(key)
            rows.append((doc['url'], digest, doc))
    return rows


def store_documents(conn, report, data, wrap_json, stored=None):
    """Bound single statements; never enter executemany's pipeline mode.

    ``stored`` maps (url, content_hash) to the database form of a document
    whose raw evidence was already sealed into a verified release bundle; the
    content hash is always that of the original document.
    """
    stored = stored or {}
    query = ('INSERT INTO lp_program_private.documents(source_url,content_hash,document) '
             'SELECT r.source_url,r.content_hash,r.document FROM jsonb_to_recordset(%s::jsonb) '
             'AS r(source_url text,content_hash text,document jsonb) WHERE true ON CONFLICT DO NOTHING')
    max_rows, max_bytes = 25, 1024 * 1024
    seen = set()
    pending = []
    pending_bytes = 2  # JSON array brackets; commas are counted as rows are added.
    with conn.cursor() as cursor:
        for url, digest, doc in document_rows(report, data):
            seen.add((url, digest))
            row = json.dumps({'source_url':url, 'content_hash':digest, 'document':stored.get((url, digest), doc)},
                             ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
            row_bytes = len(row.encode('utf-8'))
            if pending and (len(pending) >= max_rows or pending_bytes + 1 + row_bytes > max_bytes):
                cursor.execute(query, ('[' + ','.join(pending) + ']',))
                pending = []
                pending_bytes = 2
            pending_bytes += row_bytes + bool(pending)
            pending.append(row)
            # A single oversized document is retained whole in its own statement.
            if pending_bytes > max_bytes:
                cursor.execute(query, ('[' + ','.join(pending) + ']',))
                pending = []
                pending_bytes = 2
        if pending:
            cursor.execute(query, ('[' + ','.join(pending) + ']',))
    return len(seen)


def publication_phase(name, started, **counts):
    print(json.dumps({'lp_phase':name,'seconds':round(time.monotonic()-started,2),**counts}), file=sys.stderr, flush=True)


def _utf8_parts(payload):
    """Bound individual PostgreSQL text parameters to 1 MiB."""
    offset = 0
    while offset < len(payload):
        end = min(offset + 1024 * 1024, len(payload))
        while end < len(payload) and payload[end] & 0xC0 == 0x80:
            end -= 1
        yield payload[offset:end].decode('utf-8')
        offset = end


def store_collection_report(conn, report_json, run_id, institution):
    """Keep the complete JSONB report without one large client bind message.

    The temporary parts and final report share the caller's transaction. Both
    disappear on rollback; the parts also disappear after a successful commit.
    """
    payload = report_json.encode('utf-8')
    started = time.monotonic()
    conn.execute('CREATE TEMP TABLE lp_collection_report_parts '
                 '(seq integer PRIMARY KEY,payload text NOT NULL) ON COMMIT DROP')
    count = 0
    for part in _utf8_parts(payload):
        conn.execute('INSERT INTO pg_temp.lp_collection_report_parts(seq,payload) VALUES (%s,%s)',
                     (count, part))
        count += 1
    publication_phase('collection_report_parts', started, report_bytes=len(payload), parts=count)
    started = time.monotonic()
    conn.execute('INSERT INTO lp_program_private.collection_runs(run_id,institution,report) '
                 "SELECT %s,%s,string_agg(payload,'' ORDER BY seq)::jsonb "
                 'FROM pg_temp.lp_collection_report_parts', (run_id, institution))
    publication_phase('collection_report_storage', started)


# Same ceiling as scheduled report maintenance; leaves room below the free plan.
REPORT_ARCHIVE_BUDGET = 900_000_000
REPORT_ARCHIVE_CACHE_BYTES = 64 * 1024 * 1024
_STORAGE_USED_SQL = ("SELECT COALESCE(sum(CASE WHEN metadata->>'size' ~ '^[0-9]+$' "
                     "THEN (metadata->>'size')::bigint ELSE 0 END),0) FROM storage.objects")


def archive_collection_report(report, report_json, run_id):
    """Second tier: keep the full report in private Storage before any database write lock.

    Returns a verified archive locator for a small database row. Any missing
    credential, budget, upload, readback, privacy or checksum failure returns
    None so the caller keeps the previous full-JSONB database path instead of
    losing the report. No database connection is held while uploading.
    """
    started = time.monotonic()
    names = ('SUPABASE_URL', 'SUPABASE_SERVICE_ROLE_KEY', 'SUPABASE_PUBLISHABLE_KEY')
    url, key, public_key = (os.environ.get(name, '') for name in names)
    if not (url and key and public_key):
        publication_phase('collection_report_archive_fallback', started)
        return None
    raw = report_json.encode('utf-8')
    try:
        from lp_report_archive import ArchiveStore, estimate_report, validate_locator
        with connect() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            conn.execute("SET LOCAL statement_timeout='30s'")
            used = conn.execute(_STORAGE_USED_SQL).fetchone()[0]
        if int(used) + int(estimate_report(report)) > REPORT_ARCHIVE_BUDGET:
            raise ValueError('report archive budget')
        store = ArchiveStore(url, key, cache_bytes=REPORT_ARCHIVE_CACHE_BYTES)
        stub = store.put_verified(run_id, report)
        descriptor = validate_locator(stub, run_id)
        store.assert_private(stub, public_key)
        if descriptor['raw_sha256'] != hashlib.sha256(raw).hexdigest() or descriptor['raw_bytes'] != len(raw):
            raise ValueError('report archive checksum')
    except Exception:
        # Sanitized: storage responses and keys never reach logs.
        publication_phase('collection_report_archive_fallback', started)
        return None
    publication_phase('collection_report_archive', started, report_bytes=len(raw),
                      manifest_bytes=descriptor['gzip_bytes'])
    return stub


OFFLOAD_KEY_TABLE = 'lp_program_private.report_offload_keys'


def _offload_key():
    """Read the single existing offload key; publication never creates one."""
    import lp_report_offload as off
    with connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='15s'")
        if not conn.execute('SELECT to_regclass(%s) IS NOT NULL', (OFFLOAD_KEY_TABLE,)).fetchone()[0]:
            raise ValueError('offload key table missing')
        rows = conn.execute(f'SELECT key_id,key_material FROM {OFFLOAD_KEY_TABLE} LIMIT 2').fetchall()
    if len(rows) != 1:
        raise ValueError('offload key unavailable')
    key = bytes(rows[0][1])
    if off.key_id(key) != rows[0][0]:
        raise ValueError('offload key mismatch')
    return key


def offload_collection_report(report, report_json, run_id, release_store=None, key_loader=None):
    """First tier (S-2, 2026-12-05; first since the 12/2026 egress limit): seal
    the full report into an encrypted release asset, read it back and verify it
    before the publication transaction. Returns a locator stub, or None so the caller keeps the full
    JSONB path. Large reports written whole into the database preceded both
    12/4 database outages, so this path is tried before that last resort.
    """
    started = time.monotonic()
    repository, token = os.environ.get('GITHUB_REPOSITORY', ''), os.environ.get('LP_REPORT_RELEASE_TOKEN', '')
    if release_store is None and not (repository and token):
        publication_phase('collection_report_offload_unavailable', started)
        return None
    raw = report_json.encode('utf-8')
    try:
        import lp_report_offload as off
        store = release_store or off.ReleaseStore(repository, token)
        key = (key_loader or _offload_key)()
        blob, descriptor = off.seal(run_id, report, key)
        if descriptor['raw_sha256'] != hashlib.sha256(raw).hexdigest() or descriptor['raw_bytes'] != len(raw):
            raise ValueError('offload checksum')
        release = store.ensure_release()
        asset_id = store.upload(release['id'], descriptor['asset_name'], blob)
        restored = off.open_blob(run_id, store.download(asset_id, descriptor['blob_bytes']), descriptor, key)
        if off.canonical(restored) != raw:
            raise ValueError('offload read-back differs')
        stub = off.make_stub(run_id, descriptor, repository=store.repository, asset_id=asset_id)
    except Exception:
        # Sanitized: tokens, keys and release responses never reach logs.
        publication_phase('collection_report_offload_fallback', started)
        return None
    publication_phase('collection_report_offload', started, report_bytes=len(raw),
                      asset_bytes=descriptor['blob_bytes'])
    return stub


def _existing_document_keys(keys):
    """Retained (url, content_hash) pairs among ``keys``; read only."""
    if not keys:
        return set()
    with connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='60s'")
        rows = conn.execute(
            'SELECT d.source_url,d.content_hash FROM lp_program_private.documents d '
            'JOIN unnest(%s::text[],%s::text[]) AS k(u,h) ON d.source_url=k.u AND d.content_hash=k.h',
            ([k[0] for k in keys], [k[1] for k in keys])).fetchall()
    return {(row[0], row[1]) for row in rows}


def offload_document_evidence(report, data, run_id, release_store=None, key_loader=None, existing_keys=None, now=None):
    """Seal the raw evidence of newly retained documents before publication.

    Documents the database already holds are left alone (the insert keeps the
    existing row). New documents whose raw copies are worth moving are sealed
    into this month's evidence release, read back and compared; only then does
    the publication store their skeleton. Any failure returns {} so every
    document is stored whole, exactly as before: publication is never blocked
    and no evidence is dropped.
    """
    started = time.monotonic()
    repository, token = os.environ.get('GITHUB_REPOSITORY', ''), os.environ.get('LP_REPORT_RELEASE_TOKEN', '')
    if release_store is None and not (repository and token):
        publication_phase('document_evidence_offload_unavailable', started)
        return {}
    try:
        import lp_evidence_offload as ev
        rows = [(url, digest, doc) for url, digest, doc in document_rows(report, data)
                if isinstance(doc, dict) and not ev.is_offloaded(doc) and ev.saving_bytes(doc) >= ev.MIN_SAVING_BYTES]
        present = (existing_keys or _existing_document_keys)([(url, digest) for url, digest, _ in rows])
        rows = [row for row in rows if (row[0], row[1]) not in present]
        if not rows:
            publication_phase('document_evidence_offload', started, documents=0)
            return {}
        store = release_store or ev.release_store(repository, token, ev.monthly_tag(now or datetime.now(timezone.utc)))
        key = (key_loader or _offload_key)()
        release_id = store.ensure_release()['id']
        batches, batch, size = [], [], 0
        for url, digest, doc in rows:
            batch.append({'source_url': url, 'content_hash': digest, 'document': doc})
            size += len(ev.canonical(doc))
            if size >= ev.BUNDLE_RAW_LIMIT:
                batches.append(batch)
                batch, size = [], 0
        if batch:
            batches.append(batch)
        stored, asset_bytes = {}, 0
        for index, entries in enumerate(batches):
            salt = hashlib.sha256(f'{run_id}:{index}'.encode()).hexdigest()[:8]
            descriptor = ev.upload_bundle(store, release_id, key, entries, salt)
            asset_bytes += descriptor['blob_bytes']
            for entry in entries:
                skeleton = ev.make_skeleton(entry['document'], source_url=entry['source_url'],
                                            content_hash=entry['content_hash'], descriptor=descriptor,
                                            repository=store.repository, bundle=descriptor['bundle_id'],
                                            release_tag=store.release_tag)
                if ev.restore_original(skeleton, {(entry['source_url'], entry['content_hash']): entry['document']}) \
                        is not entry['document']:
                    raise ValueError('skeleton check failed')
                stored[(entry['source_url'], entry['content_hash'])] = skeleton
    except Exception:
        # Sanitized: tokens, keys and release responses never reach logs.
        publication_phase('document_evidence_offload_fallback', started)
        return {}
    publication_phase('document_evidence_offload', started, documents=len(stored), bundles=len(batches),
                      asset_bytes=asset_bytes)
    return stored


def store_report_locator(conn, stub, run_id, institution):
    """Record the verified Storage locator in the publication transaction."""
    started = time.monotonic()
    conn.execute('INSERT INTO lp_program_private.collection_runs(run_id,institution,report) '
                 'VALUES (%s,%s,%s::jsonb)',
                 (run_id, institution, json.dumps(stub, ensure_ascii=False, sort_keys=True,
                                                  separators=(',', ':'), allow_nan=False)))
    publication_phase('collection_report_storage', started)


def _state_cache_cipher():
    """Cache key from its own short read-only connection, so no key-read
    failure can touch the publication transaction. None means no cache."""
    if not os.environ.get(CACHE_ENV):
        return None
    return load_cache_cipher()[0]


def state_cache_phase(started):
    """Put the last state-evidence cache outcome into the publication log."""
    event = last_cache_event()
    if event:
        publication_phase('state_evidence_cache', started, **{f'cache_{k}' if k == 'cache' else k: v
                                                              for k, v in event.items()})


def store_public_state(conn, data, pages, run_id):
    """Store pages and their evidence together inside the caller's transaction."""
    started = time.monotonic()
    publication_phase('public_payload_serialization_started', started)
    packed = pack_state(data)
    if unpack_state(packed) != data:
        raise ValueError('Compressed state differs from the prepared evidence')
    cache_started = time.monotonic()
    publication_phase('state_evidence_cache_store', cache_started,
                      saved=remember_evidence(packed, cipher=_state_cache_cipher()))
    data_json = json.dumps(packed, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    pages_json = json.dumps(pages, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    publication_phase('public_payload_serialization', started,
                      data_bytes=len(data_json), pages_bytes=len(pages_json))
    started = time.monotonic()
    publication_phase('public_state_parts_started', started)
    conn.execute('CREATE TEMP TABLE lp_program_state_parts '
                 '(part smallint,seq integer,payload text NOT NULL,PRIMARY KEY(part,seq)) ON COMMIT DROP')
    count = 0
    for field, payload in enumerate((data_json, pages_json)):
        for seq, part in enumerate(_utf8_parts(payload)):
            conn.execute('INSERT INTO pg_temp.lp_program_state_parts(part,seq,payload) VALUES (%s,%s,%s)',
                         (field, seq, part))
            count += 1
    publication_phase('public_state_parts_storage', started, parts=count)
    started = time.monotonic()
    publication_phase('public_state_storage_started', started)
    conn.execute(
        "WITH reassembled AS (SELECT part,string_agg(payload,'' ORDER BY seq)::jsonb AS document "
        'FROM pg_temp.lp_program_state_parts GROUP BY part) '
        'INSERT INTO lp_program_private.program_state(id,data,pages,run_id) VALUES '
        '(1,(SELECT document FROM reassembled WHERE part=0),(SELECT document FROM reassembled WHERE part=1),%s) '
        'ON CONFLICT(id) DO UPDATE SET data=EXCLUDED.data,pages=EXCLUDED.pages,run_id=EXCLUDED.run_id,updated_at=now()',
        (run_id,))
    publication_phase('public_state_storage', started)


def connect():
    import psycopg
    return psycopg.connect(os.environ['SUPABASE_DB_URL'], connect_timeout=20, prepare_threshold=None, application_name='lp-program-publisher')


def read_review_decisions(conn):
    return [row[0] for row in conn.execute(
        'SELECT to_jsonb(d) FROM lp_program_private.review_decisions d ORDER BY id').fetchall()]


def baseline(conn, *, review_decisions=None):
    started = time.monotonic()
    row = read_packed_state(conn)
    state_cache_phase(started)
    data = unpack_state(row[0] if row else json.loads((ROOT/'data/lp_programs_pilot.json').read_text()))
    data['review_decisions'] = read_review_decisions(conn) if review_decisions is None else review_decisions
    return data


def source_index(conn):
    rows = conn.execute(
        "SELECT DISTINCT document->>'institution_id', document->>'title', source_url "
        "FROM lp_program_private.documents WHERE document->>'title' IS NOT NULL"
    ).fetchall()
    return {'notices': [{'institution_id': institution, 'title': title, 'url': url}
                        for institution, title, url in rows]}


def growth_failure(report):
    """The recorded failure of this run's growth-finance collection, or None when it was read.

    Only a failure the collector recorded (its failure report, or a missing or broken file) keeps the
    stored growth data and lets the other institutions save. An empty result or no verified
    program without a recorded reason stops the whole publication, as before."""
    if report.get('error'):
        return str(report['error'])[:300]
    if not report.get('notices'):
        raise ValueError('Empty collection cannot replace published data')
    if not report.get('programs'):
        raise ValueError('No verified programs; keep existing publication')
    return None


def source_status(current, institution, checked_at, error=None):
    """One institution's state in this publication: read, or kept as last verified with its error."""
    previous = (current.get('source_status') or {}).get(institution) or {}
    if error is None:
        return {'state': 'read', 'checked_at': checked_at, 'last_read_at': checked_at}
    return {'state': 'kept_previous', 'checked_at': checked_at, 'error': str(error)[:300],
            'last_read_at': previous.get('last_read_at')}


def prepare(current, report, gp_profiles=None):
    current, report = clean_database_text(current), clean_database_text(report)
    # Each institution stands alone: a failed or empty source keeps its stored data and its
    # error; the verified changes of the others are saved. '빈 결과로 덮어쓰지 않는다' stays: an empty
    # result never replaces anything, and a run in which nothing was read saves nothing.
    growth_error = growth_failure(report)
    growth_read = [] if growth_error else report['notices']
    priority = report.get('priority_sources', {})
    side_read = any(((report.get(key) or {}).get('notices')) for key in ('shared_collection', 'institution_collection'))
    if growth_error and not side_read and not any(source.get('notices') and not source.get('error')
                                                  for source in priority.values()):
        raise ValueError('No source was read; keep existing publication')
    status = {'kgrowth': source_status(current, 'kgrowth', report['checked_at'], growth_error)}
    data = copy.deepcopy(current)
    updates = [] if growth_error else report.get('programs', [])
    existing = {p['id']: p for p in data['programs']}
    for p in updates:
        if p.get('institution_id') != 'kgrowth' or p['id'] not in existing:
            raise ValueError('Unreviewed program cannot be auto-published')
        if not report.get('requires_review') and not existing[p['id']].get('manual_review_id'):
            existing[p['id']] = p
    # Independently re-project approved sources; never trust a candidate payload
    # as permission to introduce a new public program.
    additions, holds = reviewed_programs(growth_read, report['checked_at']) if not growth_error else ([], [])
    for p in additions:
        if not existing.get(p['id'], {}).get('manual_review_id'):
            existing[p['id']] = p
    # Discover and re-extract without trusting the collector's prepared facts.
    # Reviewed source identity/GP history is retained; offering numbers come
    # directly from the current, independently validated attachment text.
    growth_terms, growth_term_holds, growth_candidates = discover_growth_terms(growth_read)
    verified = {p['id'] for p in additions}
    growth_unlinked = []
    for candidate in growth_candidates:
        program = next((p for p in existing.values() if p['institution_id'] == 'kgrowth'
                        and candidate['url'] in {e['url'] for e in p['events']}), None)
        if program and not program.get('auto_extracted'):
            if program['id'] in verified and not program.get('manual_review_id') and candidate['url'] in growth_terms:
                terms = copy.deepcopy(growth_terms[candidate['url']])
                planned = terms.pop('planned_schedule', [])
                program.update(terms)
                program['schedule_stages'] = [s for s in program.get('schedule_stages', [])
                                              if not (s.get('status') == 'planned' and s.get('source_url') == candidate['url'])] + planned
                program['schedule_stages'].sort(key=lambda s: s['date'])
        else:
            growth_unlinked.append(candidate)
    priority_holds = []
    fresh_priority_notices = []
    supporting = {n['url']: copy.deepcopy(n) for n in current.get('supporting_notices', [])}
    projectors = {'ktcu': project_ktcu, 'koreapost': project_post, 'kexim': project_kexim}
    for institution, source in priority.items():
        if institution not in projectors:
            raise ValueError(f'Unknown LP source: {institution}')
        notices = source.get('notices', [])
        priority_holds.extend(source.get('holds', []))
        priority_holds.extend(source.get('supporting_holds', []))
        for related in source.get('supporting_notices', []):
            supporting[related['url']] = copy.deepcopy(related)
        if not notices or source.get('error'):
            # Not read this run (failed, missing or empty): its stored notices and programs stay.
            status[institution] = source_status(current, institution, report['checked_at'],
                                                source.get('error') or '공고 0건: 이전 자료 유지')
            continue
        try:
            projected, source_holds = projectors[institution](notices, report['checked_at'])
            if any(program['institution_id'] != institution for program in projected):
                raise ValueError('LP program institution differs from official source')
        except Exception as error:
            # One institution's projection failure keeps that institution's stored data only.
            status[institution] = source_status(current, institution, report['checked_at'],
                                                f'{type(error).__name__}: {error}')
            priority_holds.append({'program_id': institution, 'reason': f'공식 자료 반영 실패, 이전 자료 유지: {type(error).__name__}'})
            continue
        status[institution] = source_status(current, institution, report['checked_at'])
        priority_holds.extend(source_holds)
        fresh_priority_notices.extend({**n, 'institution_id': institution} for n in notices)
        for program in projected:
            if not existing.get(program['id'], {}).get('manual_review_id'):
                existing[program['id']] = program
    data['programs'] = list(existing.values())
    data['accepted_notices'] = copy.deepcopy(report.get('accepted_notices', current.get('accepted_notices', [])))
    if growth_error:
        data['tracked_notices'] = copy.deepcopy(current.get('tracked_notices', []))
        data['candidate_groups'] = copy.deepcopy(current.get('candidate_groups', []))
    else:
        data['tracked_notices'] = copy.deepcopy(report.get('tracked_notices', report['notices']))
        data['candidate_groups'] = copy.deepcopy(report.get('candidate_groups', []))
    # A listing may age out a notice or a source may fail temporarily. Keep
    # previously observed official documents until their program is reviewed.
    retained = {n['url']: copy.deepcopy(n) for n in current.get('priority_notices', [])}
    for notice in fresh_priority_notices:
        previous = retained.get(notice['url'])
        if previous and previous.get('attachment_hashes') == notice.get('attachment_hashes'):
            # A transient text-extraction failure must not forget evidence
            # already read from the very same official attachment bytes.
            old_texts = previous.get('attachment_texts', {})
            notice['attachment_texts'] = {**old_texts, **{url: text for url, text in notice.get('attachment_texts', {}).items() if text.strip()}}
        retained[notice['url']] = notice
    data['priority_notices'] = list(retained.values())
    data['supporting_notices'] = list(supporting.values())
    grouped = {institution: [n for n in data['priority_notices'] if n.get('institution_id') == institution]
               for institution in projectors}
    priority_suggestions = (suggest_ktcu(grouped['ktcu'], existing['ktcu-2026-blind-pef']['title'])
                            + suggest_post(grouped['koreapost']) + suggest_kexim(grouped['kexim']))
    data['link_suggestions'] = link_suggestions(growth_read) + priority_suggestions
    discovered = (discover_ktcu(grouped['ktcu']) + discover_post(grouped['koreapost'])
                  + discover_kexim(grouped['kexim']))
    official_notices = data['priority_notices'] + data['supporting_notices']
    data['discovery_candidates'] = assess_candidates(discovered, official_notices)
    data['discovery_terms'], joint_holds = discovered_joint_terms(data['discovery_candidates'], official_notices)
    growth_notices = [{**n, 'institution_id': 'kgrowth'} for n in growth_read]
    # Reassess mixed/unknown legal forms from offering text only, excluding forms.
    from kgrowth_notice_terms import is_offering_text
    growth_scoped = [{**n, 'attachment_texts': {u: t for u, t in n.get('attachment_texts', {}).items()
                                              if is_offering_text(t)}} for n in growth_notices]
    growth_candidates = assess_candidates(growth_unlinked, growth_scoped)
    data['discovery_candidates'].extend(growth_candidates)
    if growth_error:
        data['kgrowth_offering_terms'] = copy.deepcopy(current.get('kgrowth_offering_terms', {}))
        data['attachment_coverage'] = copy.deepcopy(current.get('attachment_coverage', {}))
        data['extraction_holds'] = copy.deepcopy(current.get('extraction_holds', []))
    else:
        data['kgrowth_offering_terms'] = growth_terms
        data['attachment_coverage'] = copy.deepcopy(report.get('collection_coverage', {}))
        data['extraction_holds'] = growth_term_holds
    data['source_status'] = {**copy.deepcopy(current.get('source_status') or {}), **status}
    automatic, automatic_holds = project_discovered(discovered, official_notices, report['checked_at'])
    growth_automatic, growth_automatic_holds = project_discovered(growth_candidates, growth_scoped, report['checked_at'])
    automatic.extend(growth_automatic)
    automatic_holds.extend(growth_automatic_holds)
    automatic_ids = {p['id'] for p in automatic}
    hold_ids = {h['program_id'] for h in automatic_holds}
    for p in existing.values():
        if p.get('auto_extracted') and p['id'] not in automatic_ids | hold_ids:
            automatic_holds.append({'program_id': p['id'], 'reason': '현재 원문에서 PE 범위 또는 필수 항목 재확인 불가; 기존 공개본 유지'})
    for program in automatic:
        # A basic notice can later gain fully parsed terms without changing its
        # public URL or creating a second card for the same recruitment source.
        original_urls = {e['url'] for e in program['events'] if e['type'] == '모집 공고'}
        matching = [p for p in existing.values() if p['institution_id'] == program['institution_id']
                    and original_urls & {e['url'] for e in p['events'] if e['type'] == '모집 공고'}]
        if len(matching) > 1:
            automatic_holds.append({'program_id': program['id'], 'reason': '복수 기존 모집 사업 연결; 기존 공개본 유지'})
            continue
        if matching and matching[0]['id'] != program['id']:
            if not (matching[0].get('basic_publication') or matching[0].get('auto_extracted')):
                continue
            program['id'] = matching[0]['id']
        if not existing.get(program['id'], {}).get('manual_review_id'):
            existing[program['id']] = program
    data['programs'] = list(existing.values())
    data['program_holds'] = holds + priority_holds + automatic_holds + joint_holds
    shared=report.get('shared_collection')
    if shared is not None:
        shared=reuse_native_originals(shared,growth_notices+official_notices,report['checked_at'])
    data.update(update_shared_catalog(current, shared, report['checked_at']))
    data.update(update_institution_catalog(current, report.get('institution_collection'), report['checked_at']))
    for line in board_shrink.summary_lines(data['institution_collection_coverage']):
        print(f'::warning title=LP 확인 필요한 줄어듦::{line}', file=sys.stderr)
    data.update(update_history_catalog(current, (report.get('institution_collection') or {}).get('history_import'),
                                       report['checked_at']))
    seen_urls = {n['url'] for n in data['discovery_candidates']}
    data['discovery_candidates'].extend(n for n in data['shared_discovery_candidates'] if n['url'] not in seen_urls)
    apply_decisions(data, growth_read, current.get('review_decisions', []))
    data['programs'], basic_holds = publish_basic_notices(data, growth_notices, report['checked_at'],
                                                          known_gp_names=frozenset((gp_profiles or {}).values()))
    data['basic_publication_holds'] = basic_holds
    # A reviewed scope error leaves the lists; its old URL explains why.
    institution_names = {p['institution_id']: p.get('institution_name', '') for p in current.get('programs', [])}
    reviewed_withdrawals = withdrawals.load()
    data['programs'], data['program_withdrawals'] = withdrawals.apply(current, data['programs'], reviewed_withdrawals)
    # Each withdrawal's attachment fingerprint is matched with the originals this run read or keeps. A
    # changed original keeps the program withdrawn and asks for a review; it never stops the other
    # institutions' save. The counts reach the run summary through the stored check.
    held_notices = [*growth_read, *((report.get('institution_collection') or {}).get('notices') or []),
                    *((report.get('shared_collection') or {}).get('notices') or []),
                    *(n for source in (report.get('priority_sources') or {}).values()
                      for n in ((source or {}).get('notices') or []) if isinstance(source, dict))]
    for key in ('priority_notices', 'supporting_notices', 'institution_notices', 'shared_notices', 'history_notices'):
        held_notices += data.get(key) or []
    data['program_withdrawal_checks'] = withdrawals.verify(reviewed_withdrawals, held_notices)
    data['program_holds'] = data.get('program_holds', []) + [
        {'program_id': program_id, 'reason': withdrawals.CHANGED_REASON}
        for program_id in data['program_withdrawal_checks']['changed']]
    # Reviewed PE credit leagues stay public but are labelled `크레딧` (user decision 2026-12-04).
    # A review that no longer fits one program, or that a newer notice overtook, is listed for that
    # program only; every other program still publishes (lp_review_guard, 2027-01-01).
    review_holds = []
    credit_programs.apply(data['programs'], credit_programs.load(), holds=review_holds)
    # Offering figures a reviewer corrected against the original (e.g. 과기공 2025 상반기).
    reviewed_terms = term_reviews.load()
    term_reviews.apply(data['programs'], reviewed_terms, holds=review_holds)
    # A limit word a reader left out of a label, restored from the original (e.g. '총 1,500억원 이내').
    # One program's label that no longer fits holds that program only; the others still publish.
    _, label_holds = term_reviews.apply_labels(data['programs'], term_reviews.load_labels())
    # Submission deadlines a reviewer read from the original (e.g. 2026 IBK 혁신펀드).
    deadline_reviews.apply(data['programs'], deadline_reviews.load(), holds=review_holds)
    # Official result notices a reviewer tied to their call (e.g. 산업은행 세컨더리 소형 재공고).
    official_results.apply(data['programs'], official_results.load(), holds=review_holds)
    label_holds = review_holds + label_holds
    for hold in label_holds:
        print(f"::warning title=LP 검토 값 건너뜀::{hold['program_id']}: {hold['reason']}", file=sys.stderr)
    # A published deadline, amount, result or manager never disappears without a reviewed reason:
    # the program keeps its previous version and is listed as '확인 필요' (lp_fact_guard).
    # A loss stands only when a new original read in this run gave the new value, or its title says the
    # outcome ends (a cancellation never empties amount or schedule). A new call whose deadline was not
    # read empties the old deadline and lists it for a judgment.
    source_text = fact_guard.notice_text_index(
        growth_read, data.get('priority_notices'), data.get('supporting_notices'),
        data.get('institution_notices'), data.get('shared_notices'), data.get('history_notices'))
    data['programs'], data['kept_previous_facts'] = fact_guard.keep_previous(
        current.get('programs', []), data['programs'], data['program_withdrawals'],
        current.get('kept_previous_facts', []), str(report['checked_at'])[:10], source_text=source_text,
        reviewed=term_reviews.amount_reviews(reviewed_terms))
    data['program_holds'] = data.get('program_holds', []) + label_holds + [
        {'program_id': k['program_id'], 'reason': k['reason'] + ' (' + ', '.join(k['lost']) + f", {k['since']}부터)"}
        for k in data['kept_previous_facts']]
    # A merged duplicate's published URL stays as an alias of the kept program.
    data['program_aliases'] = update_aliases(current, data['programs'], basic_holds, load_alias_seeds())
    data['as_of'] = str(report['checked_at'])[:10]
    validate(data)
    # Press-reported results only where no official roster exists (labelled, sourced).
    from lp_reported_results import load_reported_results
    data['reported_results'], data['reported_result_holds'] = load_reported_results(data['programs'])
    # Reviewed formation/commitment facts (E-3 step 3); held entries never block.
    from lp_fund_commitments import load_fund_commitments
    data['fund_commitments'], data['fund_commitment_holds'] = load_fund_commitments(data['programs'])
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        built = build(data, out, gp_profiles=gp_profiles)
        # LP -> GP public contract, served by lp_public_notice_context().
        data['public_notice_context'] = built['public_notice_context']
        if gp_profiles:
            # The GP contract this publication used; the fallback for the next
            # publication if GP cannot be read then.
            data['gp_profile_contract'] = {'profiles': dict(sorted(gp_profiles.items()))}
        pages = {p.name:p.read_text() for p in out.glob('*.html')}
        for name, html in alias_pages(data['programs'], data['program_aliases']).items():
            if name in pages:
                raise ValueError('Program alias collides with a published page')
            pages[name] = html
        for name, html in withdrawals.pages(data['program_withdrawals'], institution_names).items():
            if name in pages:
                raise ValueError('Program withdrawal notice collides with a published page')
            pages[name] = html
        from lp_review_preview import render_review
        pages['review.html'] = render_review(data, report, current)
    return data, pages


def publication_revision(conn):
    """Compare both published state and all review edits under the write lock."""
    state = conn.execute('SELECT run_id, updated_at FROM lp_program_private.program_state WHERE id=1').fetchone()
    return state, read_review_decisions(conn)


def baseline_publication(state):
    if state is None:
        return None
    run_id, updated_at = state
    return {'run_id': run_id, 'updated_at': str(updated_at)}


def read_exported_baseline(path, revision_path, revision):
    """Reuse the exact file this job exported from the same publication and reviews."""
    state, reviews = revision
    if state is None:
        return None
    try:
        receipt = json.loads(revision_path.read_bytes())
        if not isinstance(receipt, dict) or receipt.get('publication') != baseline_publication(state):
            return None
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt.get('sha256'):
            return None
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or not isinstance(data.get('programs'), list)
            or data.get('review_decisions') != reviews):
        return None
    return data


# GP public contract (docs/data_operating_model.md): the published GP snapshot's
# profile pages gp-<id>.html and the manager name in their <h1>. Read-only.
GP_PROFILE_SQL = (
    "SELECT substring(p.page_path from '^gp-([0-9]+)[.]html$'), "
    "btrim(substring(p.page_html from '<h1[^>]*>([^<]+)</h1>')) "
    "FROM public.gp_public_pages p WHERE p.snapshot_id = ("
    "SELECT s.snapshot_id FROM public.gp_public_snapshots s WHERE s.status = 'published' "
    "ORDER BY s.published_at DESC NULLS LAST LIMIT 1) AND p.page_path ~ '^gp-[0-9]+[.]html$'"
)


def load_gp_profiles():
    """Enrichment only: any failure means no GP profile links, never a failed publication."""
    started = time.monotonic()
    try:
        with connect() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            conn.execute("SET LOCAL statement_timeout='20s'")
            rows = conn.execute(GP_PROFILE_SQL).fetchall()
        profiles = {str(pid): name for pid, name in rows if pid and name}
    except Exception as exc:  # noqa: BLE001 - contract outage must not block LP
        print(json.dumps({'gp_profile_contract_error': type(exc).__name__}), file=sys.stderr, flush=True)
        publication_phase('gp_profile_contract_unavailable', started)
        return {}
    publication_phase('gp_profile_contract', started, profiles=len(profiles))
    return profiles


def load_brief_context():
    """Enrichment only: a Brief read failure keeps the previous related articles.

    Enabled by LP_BRIEF_ARCHIVE_URL (the published Brief archive) in the
    publication workflow; without it the stored context is kept as it is.
    """
    url = os.environ.get('LP_BRIEF_ARCHIVE_URL', '').strip()
    if not url:
        return None
    started = time.monotonic()
    try:
        from lp_brief_links import context_from_archive, fetch_archive
        checked = datetime.now(timezone.utc).isoformat(timespec='seconds')
        context = context_from_archive(fetch_archive(url), read_at=checked)
    except Exception as exc:  # noqa: BLE001 - Brief outage must not block LP
        print(json.dumps({'brief_context_error': type(exc).__name__}), file=sys.stderr, flush=True)
        publication_phase('brief_context_unavailable', started)
        return None
    publication_phase('brief_context', started, programs=len(context['programs']),
                      institutions=len(context['institutions']))
    return context


def gp_profiles_or_previous(profiles, current):
    """Keep the last good GP contract when the GP read fails.

    A GP outage must not strip GP profile links that LP pages already showed
    (docs/data_operating_model.md: never replace the last good context with
    nothing). The previous map is the one stored with the published LP data.
    """
    if profiles:
        return profiles
    started = time.monotonic()
    kept = (current.get('gp_profile_contract') or {}).get('profiles') or {}
    kept = {str(pid): str(name) for pid, name in kept.items() if pid and name}
    publication_phase('gp_profile_contract_previous', started, profiles=len(kept))
    return kept


def prepare_publication(report, *, exported_baseline=None):
    # Release the pooled database connection before expensive source replay.
    # A single read snapshot keeps the baseline and its revision consistent.
    started = time.monotonic()
    expected_run = os.environ.get('LP_EXPECTED_PUBLICATION_BASELINE')
    with connect() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        conn.execute("SET LOCAL statement_timeout='120s'")
        revision = publication_revision(conn)
        if expected_run and (not revision[0] or revision[0][0] != expected_run):
            raise ValueError('Public model changed since history-import preflight')
        current = read_exported_baseline(*exported_baseline, revision) if exported_baseline else None
        source = 'database' if current is None else 'runner_export'
        if current is None:
            current = baseline(conn, review_decisions=revision[1])
    publication_phase('publication_baseline', started, source=source)
    gp_profiles = gp_profiles_or_previous(load_gp_profiles(), current)
    started = time.monotonic()
    brief_context = load_brief_context()
    if brief_context:
        # Brief -> LP related articles; otherwise the stored previous context stays.
        current = {**current, 'brief_context': brief_context}
    data, pages = prepare(current, report, gp_profiles=gp_profiles)
    publication_phase('source_validation_and_pages', started, programs=len(data['programs']))
    return data, pages, revision


def prepare_historical_addition(payload, expected_run, checked_at):
    """Publish a pinned historical addition or a verified follow-up on an existing page."""
    from lp_history_import_preflight import gp_contract, proposal, retained_gp_context
    from lp_reported_results import load_reported_results

    started = time.monotonic()
    with connect() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        conn.execute("SET LOCAL statement_timeout='120s'")
        revision = publication_revision(conn)
        if not revision[0] or revision[0][0] != expected_run:
            raise ValueError('Public model changed since history-import preflight')
        cache_started = time.monotonic()
        row = read_packed_state(conn, ('pages',))
        state_cache_phase(cache_started)
    current, old_pages = unpack_state(row[0]), row[1]
    current['review_decisions'] = revision[1]
    publication_phase('publication_baseline', started)

    started = time.monotonic()
    data, summary = proposal(current, payload, checked_at)
    added = summary['new_programs']
    updated = summary['updated_programs']
    # The proposal verifies surviving source versions. A new program can
    # legitimately cite a joint result already retained for another program.
    if bool(added) == bool(updated) or summary['reused_program_ids']:
        raise ValueError('Pinned import must add unpublished programs or verified stages on one program')
    new_ids = {p['id'] for p in added}
    if added:
        previous_results = current.get('reported_results', {})
        results, holds = load_reported_results(added)
        new_result_holds = [h for h in holds if h['program_id'] in new_ids]
        if new_ids & previous_results.keys() or any(h['reason'] != 'official result exists' for h in new_result_holds):
            raise ValueError('Historical addition has conflicting reported results')
        if results:
            data['reported_results'] = {**previous_results, **results}
        if 'reported_result_holds' in current or new_result_holds:
            data['reported_result_holds'] = [h for h in current.get('reported_result_holds', []) if h['program_id'] not in new_ids]
            data['reported_result_holds'].extend(new_result_holds)

    aliases = alias_pages(current['programs'], current.get('program_aliases', {}))
    required_pages = {'review.html', 'index.html', 'institution-directory.html'} | {
        f"program-{p['id']}.html" for p in current['programs']}
    changed_pages = {f"program-{row['id']}.html" for row in updated}
    if added:
        changed_pages.update({'index.html', 'institution-directory.html', 'institution-gp-matrix.html',
                              *(f"institution-{p['institution_id']}.html" for p in added)})
    new_pages = {f'program-{program_id}.html' for program_id in new_ids}
    if (not isinstance(old_pages, dict) or any(not old_pages.get(n) for n in required_pages)
            or any(old_pages.get(n) != html for n, html in aliases.items()) or new_pages & old_pages.keys()):
        raise ValueError('Historical addition would lose or replace an existing public URL or review page')
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        profiles = current.get('gp_profile_contract', {}).get('profiles', {})
        context = build(copy.deepcopy(data), out, gp_profiles=profiles)['public_notice_context']
        previous_context = current.get('public_notice_context')
        retained_context = retained_gp_context(context, added)
        if previous_context is not None and retained_context != gp_contract(previous_context):
            raise ValueError('Historical addition changed existing GP selection context')
        gp_changed = gp_contract(context) != retained_context
        if gp_changed or previous_context is not None:
            data['public_notice_context'] = context
        if gp_changed:
            changed_pages.update(p.name for p in out.glob('selected-gp-*.html'))
            changed_pages.add('institution-gp-matrix.html')
        pages = {**old_pages, **{name: (out / name).read_text() for name in changed_pages | new_pages}}

    notices = data['history_notices'][summary['history_notices_before']:]
    report = {'kind': 'lp_history_import_publication_v1', 'checked_at': payload['checked_at'],
              'prepared_at': checked_at, 'baseline_run_id': expected_run, 'new_program_ids': sorted(new_ids),
              'updated_program_ids': [row['id'] for row in updated],
              'notices': notices, 'official_http_requests': 0}
    publication_phase('source_validation_and_pages', started, programs=len(data['programs']))
    return report, data, pages, revision


SNAPSHOT_ENV = 'LP_STATE_SNAPSHOT'
COPY_LOCAL_ENV = 'LP_STATE_COPY_LOCAL'


def check_state_copy(conn):
    """With LP_STATE_SNAPSHOT=required (the daily collection), write only over the stored run
    a confirmed sealed copy was taken of (lp_state_snapshot, 'seal' and 'confirm' steps).

    Runs inside the write transaction, after the publisher's lock: a save that slipped in
    between the copy and this save, or a missing or unconfirmed copy, keeps the existing
    publication. Elsewhere (manual recovery, history import) it does nothing.
    """
    if os.environ.get(SNAPSHOT_ENV, '') != 'required':
        return None
    try:
        local = json.loads(Path(os.environ.get(COPY_LOCAL_ENV, '')).read_text())
    except (OSError, ValueError):
        local = {}
    if not local.get('confirmed') or not local.get('run_id'):
        raise RuntimeError('No confirmed state copy before save; keep existing publication')
    row = conn.execute('SELECT run_id FROM lp_program_private.program_state WHERE id=1').fetchone()
    if row is None or row[0] != local['run_id']:
        raise RuntimeError('Stored state changed after its copy was taken; keep existing publication')
    return local['state_fingerprint']


def publish_prepared(report, data, pages, revision, institution, wrap_json=None, *, source_only=False):
    if wrap_json is None:
        from psycopg.types.json import Jsonb
        wrap_json = Jsonb
    started = time.monotonic()
    report_json = json.dumps(report, sort_keys=True, ensure_ascii=False,
                             separators=(',', ':'), allow_nan=False)
    stamp = datetime.now(timezone.utc).isoformat()
    run_id = hashlib.sha256((stamp+report_json).encode()).hexdigest()[:24]
    publication_phase('collection_report_serialization', started, report_bytes=len(report_json.encode('utf-8')))
    # Egress (12/2026): the free sealed release asset comes first. The Storage
    # tier downloads existing chunks and reads every upload back, which is
    # Supabase egress on each collection; it stays as the second tier.
    stub = offload_collection_report(report, report_json, run_id)
    if stub is None:
        stub = archive_collection_report(report, report_json, run_id)
    stored = offload_document_evidence(report, {} if source_only else data, run_id)
    with connect() as conn:
        # READ COMMITTED sees changes made while this lock was waiting.
        conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        conn.execute("SET LOCAL lock_timeout='20s'")
        conn.execute("SET LOCAL statement_timeout='120s'")
        conn.execute("SET LOCAL idle_in_transaction_session_timeout='300s'")
        started = time.monotonic()
        conn.execute('SELECT pg_advisory_xact_lock(728160921)')
        publication_phase('publication_lock', started)
        if publication_revision(conn) != revision:
            raise RuntimeError('LP publication or review changed during source validation; keep existing publication')
        copied = check_state_copy(conn)
        if copied:
            publication_phase('state_copy_matches', time.monotonic(), state=copied[:16])
        started = time.monotonic()
        if stub is not None:
            store_report_locator(conn, stub, run_id, institution)
        else:
            store_collection_report(conn, report_json, run_id, institution)
        documents = store_documents(conn, report, {} if source_only else data, wrap_json, stored)
        publication_phase('evidence_storage', started, documents=documents)
        store_public_state(conn, data, pages, run_id)
        started = time.monotonic()
    publication_phase('publication_commit', started)
    return run_id


PRIORITY_SOURCES = ('ktcu', 'koreapost', 'kexim')


def read_side_collection(path, label, key):
    """A side collection file, or None when it is missing or not a JSON object with `key`.

    One broken file keeps that source's previous data (as a missing file always did) instead of
    stopping the whole save (12/31 review). The growth collection itself stays required.
    """
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text())
    except (ValueError, UnicodeDecodeError):
        value = None
    if not isinstance(value, dict) or not isinstance(value.get(key), (list, dict)):
        print(f'::warning title=LP {label} 수집 파일 깨짐::{path.name}: 이전 자료 유지', file=sys.stderr)
        return None
    return value


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--export-baseline', type=Path)
    parser.add_argument('--export-baseline-revision', type=Path)
    parser.add_argument('--reuse-baseline', type=Path, nargs=2, metavar=('BASELINE', 'REVISION'))
    parser.add_argument('--export-source-index', type=Path)
    parser.add_argument('--collection', type=Path)
    parser.add_argument('--priority-collection', type=Path)
    parser.add_argument('--shared-collection', type=Path)
    parser.add_argument('--institution-collection', type=Path)
    parser.add_argument('--history-import', type=Path)
    parser.add_argument('--history-import-sha256')
    args = parser.parse_args()
    if args.export_baseline_revision and (
            not args.export_baseline or args.export_source_index
            or args.export_baseline_revision.resolve() == args.export_baseline.resolve()):
        parser.error('--export-baseline-revision needs a distinct --export-baseline output')
    if args.reuse_baseline and (args.export_source_index or args.export_baseline or args.history_import):
        parser.error('--reuse-baseline applies only to regular collection publication')
    if args.export_source_index or args.export_baseline:
        with connect() as conn:
            if args.export_baseline_revision:
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                conn.execute("SET LOCAL statement_timeout='120s'")
                state, reviews = publication_revision(conn)
                value = baseline(conn, review_decisions=reviews)
            else:
                conn.execute('SET TRANSACTION READ ONLY')
                value = source_index(conn) if args.export_source_index else baseline(conn)
        target = args.export_source_index or args.export_baseline
        raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
        target.write_bytes(raw)
        if args.export_baseline_revision:
            receipt = {'publication': baseline_publication(state), 'sha256': hashlib.sha256(raw).hexdigest()}
            args.export_baseline_revision.write_text(json.dumps(receipt), encoding='utf-8')
        return
    if args.history_import:
        from lp_history_import_preflight import load_import, MAX_IMPORT_BYTES

        expected_run = os.environ.get('LP_EXPECTED_PUBLICATION_BASELINE', '')
        if (not args.history_import_sha256 or not re.fullmatch('[a-f0-9]{24}', expected_run)
                or args.history_import.stat().st_size > MAX_IMPORT_BYTES
                or any((args.collection, args.priority_collection, args.shared_collection, args.institution_collection))):
            parser.error('Pinned historical candidate and an exclusive public baseline are required')
        payload = load_import(args.history_import.read_bytes(), args.history_import_sha256)
        report, data, pages, revision = prepare_historical_addition(payload, expected_run, datetime.now(timezone.utc).isoformat())
        report['candidate_sha256'] = args.history_import_sha256
        run_id = publish_prepared(report, data, pages, revision, 'lp_history', source_only=True)
        print_receipt(run_id, report, data)
        return
    if not args.collection or args.history_import_sha256:
        parser.error('A collection or pinned historical candidate is required')
    # A missing or broken growth collection is that institution's failure, not the whole save's.
    report = read_side_collection(args.collection, '성장금융', 'notices') or {
        'checked_at': datetime.now(timezone.utc).isoformat(), 'notices': [], 'programs': [],
        'error': '성장금융 수집 파일 없음 또는 깨짐; 이전 자료 유지'}
    if args.priority_collection:
        priority_report = read_side_collection(args.priority_collection, '우선 기관', 'sources')
        report['priority_sources'] = (priority_report['sources'] if priority_report is not None else
            {source: {'notices': [], 'holds': [{'stage': 'listing', 'error': '우선 기관 수집 파일 없음 또는 깨짐; 이전 자료 유지'}]}
             for source in PRIORITY_SOURCES})
    if args.shared_collection:
        report['shared_collection'] = read_side_collection(args.shared_collection, '협회', 'notices') or {
            'notices': [], 'holds': [{'stage': 'listing', 'error': '협회 수집 파일 없음 또는 깨짐; 이전 자료 유지'}]}
    if args.institution_collection:
        report['institution_collection'] = read_side_collection(args.institution_collection, '기관 게시판', 'notices') or {
            'notices': [], 'holds': [{'stage': 'institution_listing', 'error': '기관 게시판 수집 파일 없음 또는 깨짐; 이전 자료 유지'}]}
    # Late original searches happen after the native collection report.
    report['collection_checked_at'] = report['checked_at']
    report['checked_at'] = datetime.now(timezone.utc).isoformat()
    report = clean_database_text(report)
    data, pages, revision = prepare_publication(report, exported_baseline=args.reuse_baseline)
    run_id = publish_prepared(report, data, pages, revision,
                             'multi_lp' if args.priority_collection else 'kgrowth')
    print_receipt(run_id, report, data)


def print_receipt(run_id, report, data):
    from lp_stored_publication import content_fingerprint
    print(json.dumps({'run_id':run_id,'programs':len(data['programs']),'program_ids':[p['id'] for p in data['programs']],
                      # The same fingerprint is computed from the stored programs after saving.
                      'programs_sha256':content_fingerprint(data['programs']),
                      'program_aliases':data.get('program_aliases',{}),
                      'program_withdrawals':sorted(data.get('program_withdrawals',{})),
                      'programs_by_institution':dict(sorted(Counter(p['institution_id'] for p in data['programs']).items())),
                      # A growth-finance source kept as last verified counts the stored notices it kept.
                      'notices':(len(report.get('notices',[])) if (data.get('source_status') or {}).get('kgrowth',{}).get('state')!='kept_previous'
                                 else len(data.get('tracked_notices',[]))),
                      'review':len(report.get('review',[])),
                      'institution_notices':len(data.get('institution_notices',[])),
                      'institution_validation_errors':sum(h.get('stage')=='institution_validation' for h in data.get('institution_collection_holds',[])),
                      'institution_institutions':sorted({n['institution_id'] for n in data.get('institution_notices',[])}),
                      # Boards whose checked notices fell to half their baseline or less (run summary only).
                      'institution_shrinks':sorted(k for k,c in (data.get('institution_collection_coverage') or {}).items()
                                                   if isinstance(c,dict) and c.get('shrink')),
                      'history_notices':len(data.get('history_notices',[])),
                      'history_validation_errors':len(data.get('history_notice_holds',[])),
                      'shared_notices':len(data.get('shared_notices',[])),
                      'shared_originals':sum(len(n.get('original_notices',[])) for n in data.get('shared_notices',[])),
                      'shared_offering_terms':len(data.get('shared_offering_terms',{})),
                      'shared_institutions':sorted({n['institution_id'] for n in data.get('shared_notices',[])})}))

if __name__ == '__main__':
    main()
