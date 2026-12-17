"""Sealed release-asset copies of LP raw evidence kept outside Supabase (S-2 B).

``lp_program_private.documents`` keeps every retrieved notice with its raw
evidence: response bodies (``raw_base64``), listing/detail HTML snapshots and
attachment bytes. Those copies are most of the table but are only needed to
replay or re-verify a source. This module splits one stored document into

* a skeleton that stays in the database: every field except the heavy raw
  leaves inside the four evidence fields, so readable text (``body``,
  ``attachment_texts``, ``extracted``), SHA-256 values, request URLs and
  observation times remain queryable; plus a locator under ``MARKER``; and
* the exact original document, sealed (AES-256-GCM, the S-2 key held only in
  the private LP database) inside a bundle asset on the ``lp-evidence-archive``
  release of the public repository.

Readers call :func:`hydrate_documents`; it returns the exact original for any
skeleton (download, decrypt, SHA and skeleton check) and returns documents
without a locator unchanged, with no database or network call. A failure raises
``EvidenceError``: a reader never mistakes a missing copy for "no retained
source" and never fetches the official site again because of it.

This module never writes a database and never deletes an asset.
"""
from __future__ import annotations
import hashlib
import json
import re
from urllib.parse import quote, urlsplit

try:
    from . import lp_report_offload as off
except ImportError:  # collectors run with services/lp/src as their import root
    import lp_report_offload as off

MARKER = '_lp_evidence_offload'
RELEASE_TAG = 'lp-evidence-archive'
# Publication seals new documents into one release per month so no release
# approaches GitHub's per-release asset limit: lp-evidence-archive-YYYYMM.
_TAG = r'lp-evidence-archive(?:-20[0-9]{2}(?:0[1-9]|1[0-2]))?'
RELEASE_NAME = 'LP evidence archive (encrypted)'
RELEASE_BODY = ('Encrypted raw evidence of private LP source documents (AES-256-GCM). '
                'Not readable without the key held in the private LP database. '
                'Do not delete: database skeletons point at these assets.')
BUNDLE_KIND = 'lp-evidence-bundle-v1'
EVIDENCE_FIELDS = ('attachment_proofs', 'detail_proof', 'discovery_provenance', 'attachment_bytes')
# Raw copies of official responses. Everything else (texts, hashes, URLs, times,
# flags such as owner_closed) stays in the database skeleton.
HEAVY_KEYS = frozenset({'raw_base64', 'html', 'detail_html', 'listing_html', 'body_html', 'response_base64'})
# Readable text is never moved by the size catch-all.
TEXT_KEYS = frozenset({'extracted', 'text', 'texts', 'body', 'title', 'summary'})
MIN_LEAF_BYTES = 256
CATCH_ALL_BYTES = 64 * 1024
MIN_SAVING_BYTES = 16 * 1024
BUNDLE_RAW_LIMIT = 24 * 1024 * 1024
KEY_TABLE = 'lp_program_private.report_offload_keys'
_BUNDLE_ID = r'evidence-[0-9a-f]{12}-[0-9a-f]{8}'
_FIELDS = {'version', 'codec', 'key_id', 'repository', 'release_tag', 'bundle_id', 'asset_name', 'blob_sha256',
           'blob_bytes', 'bundle_sha256', 'bundle_bytes', 'source_url', 'content_hash', 'document_sha256',
           'document_bytes'}
_CACHE_LIMIT = 4


class EvidenceError(ValueError):
    """Sanitized failure: the database keeps whatever it had."""


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(document):
    try:
        return off.canonical(document)
    except off.OffloadError:
        raise EvidenceError('document is not canonical JSON') from None


def _heavy(key, value, raw_map):
    if not isinstance(value, str):
        return False
    size = len(value.encode('utf-8'))
    if size <= MIN_LEAF_BYTES:
        return False
    return raw_map or key in HEAVY_KEYS or (size > CATCH_ALL_BYTES and key not in TEXT_KEYS)


def _skeleton(value, raw_map=False):
    if isinstance(value, dict):
        return {k: _skeleton(v) for k, v in value.items() if not _heavy(k, v, raw_map)}
    if isinstance(value, list):
        return [None if _heavy(None, v, False) else _skeleton(v) for v in value]
    return value


def strip_document(document):
    """Return the database skeleton (without locator) of an original document."""
    if not isinstance(document, dict) or MARKER in document:
        raise EvidenceError('only an original document can be stripped')
    skeleton = dict(document)
    for field in EVIDENCE_FIELDS:
        if field in document:
            skeleton[field] = _skeleton(document[field], raw_map=field == 'attachment_bytes')
    return skeleton


def saving_bytes(document):
    return len(canonical(document)) - len(canonical(strip_document(document)))


def is_offloaded(document):
    return isinstance(document, dict) and MARKER in document


def bundle_id(entries, salt):
    keys = '\n'.join(f"{e['source_url']}\t{e['content_hash']}" for e in entries).encode()
    if not re.fullmatch('[0-9a-f]{8}', salt or ''):
        raise EvidenceError('invalid bundle salt')
    return f'evidence-{_sha(keys)[:12]}-{salt}'


def seal_bundle(bundle, entries, key):
    """Seal original documents; returns (blob, descriptor, {(url, hash): document_sha256})."""
    if not re.fullmatch(_BUNDLE_ID, bundle or ''):
        raise EvidenceError('invalid bundle id')
    payload = {'kind': BUNDLE_KIND, 'documents': [
        {'source_url': e['source_url'], 'content_hash': e['content_hash'], 'document': e['document']} for e in entries]}
    seen = set()
    for e in payload['documents']:
        identity = (e['source_url'], e['content_hash'])
        if identity in seen or is_offloaded(e['document']):
            raise EvidenceError('bundle entries must be unique original documents')
        seen.add(identity)
    try:
        blob, descriptor = off.seal(bundle, payload, key)
    except off.OffloadError as error:
        raise EvidenceError(str(error)) from None
    return blob, descriptor


def open_bundle(bundle, blob, descriptor, key):
    """Decrypt and verify one bundle; returns {(url, hash): original document}."""
    try:
        payload = off.open_blob(bundle, blob, descriptor, key)
    except off.OffloadError as error:
        raise EvidenceError(str(error)) from None
    if not isinstance(payload, dict) or payload.get('kind') != BUNDLE_KIND or not isinstance(payload.get('documents'), list):
        raise EvidenceError('unexpected evidence bundle payload')
    documents = {}
    for entry in payload['documents']:
        if not isinstance(entry, dict) or set(entry) != {'source_url', 'content_hash', 'document'}:
            raise EvidenceError('unexpected evidence bundle entry')
        identity = (entry['source_url'], entry['content_hash'])
        if identity in documents or not isinstance(entry['document'], dict) or is_offloaded(entry['document']):
            raise EvidenceError('duplicate or invalid evidence bundle entry')
        documents[identity] = entry['document']
    return documents


def monthly_tag(when):
    """Release tag for documents sealed at ``when`` (a datetime)."""
    return f'{RELEASE_TAG}-{when.year:04d}{when.month:02d}'


def release_store(repository, token, tag=RELEASE_TAG, transport=None):
    if not re.fullmatch(_TAG, tag or ''):
        raise EvidenceError('invalid evidence release tag')
    return off.ReleaseStore(repository, token, transport=transport, release_tag=tag,
                            release_name=RELEASE_NAME, release_body=RELEASE_BODY)


def descriptor_name(asset_name):
    return asset_name[:-len('.bin')] + '.json'


def upload_bundle(store, release_id, key, entries, salt):
    """Seal, upload, read back and compare one bundle, then its plain descriptor.

    Returns the seal descriptor. Any mismatch raises before a caller writes a
    skeleton, so a database row never points at an unverified copy.
    """
    bundle = bundle_id(entries, salt)
    blob, descriptor = seal_bundle(bundle, entries, key)
    asset_id = store.upload(release_id, descriptor['asset_name'], blob)
    documents = open_bundle(bundle, store.download(asset_id, descriptor['blob_bytes']), descriptor, key)
    for entry in entries:
        restored = documents.get((entry['source_url'], entry['content_hash']))
        if restored is None or canonical(restored) != canonical(entry['document']):
            raise EvidenceError('read-back evidence differs from the source document')
    side = json.dumps(dict(descriptor, documents=len(entries)), sort_keys=True, separators=(',', ':')).encode()
    side_id = store.upload(release_id, descriptor_name(descriptor['asset_name']), side)
    if store.download(side_id, len(side)) != side:
        raise EvidenceError('bundle descriptor read-back differs')
    return dict(descriptor, bundle_id=bundle)


def make_skeleton(original, *, source_url, content_hash, descriptor, repository, bundle, release_tag=RELEASE_TAG):
    if not re.fullmatch(_TAG, release_tag or ''):
        raise EvidenceError('invalid evidence release tag')
    raw = canonical(original)
    meta = {'version': 1, 'codec': off.CODEC, 'key_id': descriptor['key_id'], 'repository': repository,
            'release_tag': release_tag, 'bundle_id': bundle, 'asset_name': descriptor['asset_name'],
            'blob_sha256': descriptor['blob_sha256'], 'blob_bytes': descriptor['blob_bytes'],
            'bundle_sha256': descriptor['raw_sha256'], 'bundle_bytes': descriptor['raw_bytes'],
            'source_url': source_url, 'content_hash': content_hash,
            'document_sha256': _sha(raw), 'document_bytes': len(raw)}
    skeleton = strip_document(original)
    skeleton[MARKER] = meta
    validate_locator(skeleton)
    return skeleton


def validate_locator(document):
    if not is_offloaded(document):
        raise EvidenceError('not an evidence locator')
    meta = document[MARKER]
    if not isinstance(meta, dict) or set(meta) != _FIELDS:
        raise EvidenceError('invalid evidence locator schema')
    if meta['version'] != 1 or meta['codec'] != off.CODEC or not re.fullmatch(_TAG, meta['release_tag'] if isinstance(meta['release_tag'], str) else ''):
        raise EvidenceError('unsupported evidence locator')
    for field in ('blob_sha256', 'bundle_sha256', 'document_sha256'):
        if not isinstance(meta[field], str) or not re.fullmatch('[0-9a-f]{64}', meta[field]):
            raise EvidenceError('invalid evidence checksum')
    if not isinstance(meta['key_id'], str) or not re.fullmatch('[0-9a-f]{16}', meta['key_id']):
        raise EvidenceError('invalid evidence key id')
    for field, limit in (('blob_bytes', off.MAX_BLOB_BYTES), ('bundle_bytes', off.MAX_RAW_BYTES),
                         ('document_bytes', off.MAX_RAW_BYTES)):
        if type(meta[field]) is not int or not 0 < meta[field] <= limit:
            raise EvidenceError('invalid evidence size')
    if not isinstance(meta['repository'], str) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', meta['repository']):
        raise EvidenceError('invalid evidence repository')
    if not isinstance(meta['bundle_id'], str) or not re.fullmatch(_BUNDLE_ID, meta['bundle_id']):
        raise EvidenceError('invalid evidence bundle id')
    if meta['asset_name'] != f"{meta['bundle_id']}-{meta['bundle_sha256'][:16]}.bin":
        raise EvidenceError('evidence asset name does not match bundle')
    if not isinstance(meta['source_url'], str) or not isinstance(meta['content_hash'], str):
        raise EvidenceError('invalid evidence identity')
    return meta


def descriptor_of(meta):
    """The report-offload descriptor fields open_blob needs, from a locator."""
    return {'key_id': meta['key_id'], 'raw_sha256': meta['bundle_sha256'], 'raw_bytes': meta['bundle_bytes'],
            'blob_sha256': meta['blob_sha256'], 'blob_bytes': meta['blob_bytes']}


def restore_original(skeleton, documents):
    """Pick and fully check the original for one skeleton from an opened bundle."""
    meta = validate_locator(skeleton)
    original = documents.get((meta['source_url'], meta['content_hash']))
    if original is None:
        raise EvidenceError('evidence bundle lacks this document')
    raw = canonical(original)
    if len(raw) != meta['document_bytes'] or _sha(raw) != meta['document_sha256']:
        raise EvidenceError('evidence document checksum mismatch')
    bare = {k: v for k, v in skeleton.items() if k != MARKER}
    if canonical(strip_document(original)) != canonical(bare):
        raise EvidenceError('database skeleton differs from its archived original')
    return original


def public_download(repository, asset_name, expected_bytes, transport=None, tag=RELEASE_TAG):
    """Download a sealed asset of the public repository without credentials."""
    transport = transport or off._transport
    url = f'https://github.com/{repository}/releases/download/{quote(tag)}/{quote(asset_name)}'
    headers = {'Accept': 'application/octet-stream', 'User-Agent': 'kpef-lp-evidence'}
    try:
        status, response_headers, raw = transport('GET', url, headers, None, expected_bytes, off.TIMEOUT)
        if status in (301, 302, 303, 307, 308):
            location = {k.lower(): v for k, v in (response_headers or {}).items()}.get('location', '')
            parts = urlsplit(location)
            if parts.scheme != 'https' or parts.hostname not in off._OBJECT_HOSTS:
                raise EvidenceError('evidence redirect to unexpected host')
            status, _, raw = transport('GET', location, headers, None, expected_bytes, off.TIMEOUT)
    except EvidenceError:
        raise
    except Exception:
        raise EvidenceError('evidence download failed') from None
    if status != 200 or not isinstance(raw, bytes):
        raise EvidenceError(f'evidence download failed (HTTP {status})')
    return raw


def load_key(conn, expected_id):
    row = conn.execute(f'SELECT key_material FROM {KEY_TABLE} WHERE key_id=%s', (expected_id,)).fetchone()
    if not row:
        raise EvidenceError('evidence key is missing')
    key = bytes(row[0])
    if off.key_id(key) != expected_id:
        raise EvidenceError('stored evidence key does not match its id')
    return key


_bundles = {}


def hydrate_documents(conn, documents, *, download=None, key_loader=None):
    """Return the documents with every skeleton replaced by its verified original.

    Documents without a locator are returned as they are and cost no call.
    """
    documents = list(documents)
    if not any(is_offloaded(d) for d in documents):
        return documents
    download = download or (lambda meta: public_download(meta['repository'], meta['asset_name'], meta['blob_bytes'],
                                                         tag=meta['release_tag']))
    key_loader = key_loader or (lambda key_id: load_key(conn, key_id))
    keys, result = {}, []
    for document in documents:
        if not is_offloaded(document):
            result.append(document)
            continue
        meta = validate_locator(document)
        cache_key = (meta['repository'], meta['asset_name'], meta['blob_sha256'])
        opened = _bundles.get(cache_key)
        if opened is None:
            key = keys.get(meta['key_id']) or keys.setdefault(meta['key_id'], key_loader(meta['key_id']))
            opened = open_bundle(meta['bundle_id'], download(meta), descriptor_of(meta), key)
            if len(_bundles) >= _CACHE_LIMIT:
                _bundles.pop(next(iter(_bundles)))
            _bundles[cache_key] = opened
        result.append(restore_original(document, opened))
    return result
