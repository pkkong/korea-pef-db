"""Lossless private state encoding; public/reviewer SQL fields remain plain."""
import base64
import binascii
import gzip
import hashlib
import json
import os
import re
import zlib
from pathlib import Path

MARKER = '_lp_state_evidence'
MAX_RAW_BYTES = 256 * 1024 * 1024
MAX_COMPRESSED_BYTES = 50 * 1024 * 1024
# These cumulative receipts are consumed after baseline hydration, never by SQL.
EVIDENCE_KEYS = frozenset({'accepted_notices', 'tracked_notices', 'priority_notices',
                          'supporting_notices', 'shared_notices', 'institution_notices', 'history_notices'})


def _json(value):
    pending = [value]
    while pending:
        item = pending.pop()
        if type(item) is dict:
            if any(type(k) is not str for k in item):
                raise ValueError('state keys must be strings')
            pending.extend(item.values())
        elif type(item) is list:
            pending.extend(item)
        elif type(item) not in (str, int, float, bool, type(None)):
            raise ValueError('state contains a non-JSON value')
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _copy(state):
    if type(state) is not dict:
        raise ValueError('state must be an object')
    return json.loads(_json(state))


def unpack_state(state):
    state = _copy(state)
    if MARKER not in state:
        return state
    meta = state.pop(MARKER)
    fields = {'version', 'codec', 'raw_sha256', 'raw_bytes', 'gzip_sha256', 'gzip_bytes', 'payload'}
    if (type(meta) is not dict or set(meta) != fields or type(meta['version']) is not int
            or meta['version'] != 1 or meta['codec'] != 'json-gzip-base64-v1'):
        raise ValueError('invalid state evidence descriptor')
    for key, limit in [('raw_bytes', MAX_RAW_BYTES), ('gzip_bytes', MAX_COMPRESSED_BYTES)]:
        if type(meta[key]) is not int or not 0 < meta[key] <= limit:
            raise ValueError('state evidence size exceeds bounds')
    for key in ('raw_sha256', 'gzip_sha256'):
        if type(meta[key]) is not str or not re.fullmatch('[0-9a-f]{64}', meta[key]):
            raise ValueError('invalid state evidence checksum')
    value = meta['payload']
    if type(value) is not str or len(value) != 4 * ((meta['gzip_bytes'] + 2) // 3):
        raise ValueError('invalid state evidence base64 size')
    try:
        blob = base64.b64decode(value.encode('ascii'), validate=True)
    except (UnicodeError, binascii.Error, ValueError):
        raise ValueError('invalid state evidence base64') from None
    if (len(blob) != meta['gzip_bytes'] or hashlib.sha256(blob).hexdigest() != meta['gzip_sha256']
            or base64.b64encode(blob).decode('ascii') != value):
        raise ValueError('state evidence compressed checksum mismatch')
    try:
        decoder = zlib.decompressobj(31)
        raw = decoder.decompress(blob, meta['raw_bytes'] + 1)
        if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
            raise ValueError('invalid state evidence gzip boundary')
    except zlib.error:
        raise ValueError('invalid state evidence gzip') from None
    if len(raw) != meta['raw_bytes'] or hashlib.sha256(raw).hexdigest() != meta['raw_sha256']:
        raise ValueError('state evidence raw checksum mismatch')
    try:
        evidence = json.loads(raw)
        valid = (type(evidence) is dict and bool(evidence) and set(evidence) <= EVIDENCE_KEYS
                 and not set(evidence) & set(state) and _json(evidence) == raw)
    except (ValueError, UnicodeError):
        raise ValueError('invalid state evidence JSON') from None
    if not valid:
        raise ValueError('invalid or overlapping state evidence keys')
    state.update(evidence)
    return state


def pack_state(state):
    state = unpack_state(state)
    evidence = {key: state.pop(key) for key in sorted(EVIDENCE_KEYS) if key in state}
    if not evidence:
        return state
    raw = _json(evidence)
    if len(raw) > MAX_RAW_BYTES:
        raise ValueError('state evidence raw size exceeds bounds')
    blob = gzip.compress(raw, mtime=0)
    if len(blob) > MAX_COMPRESSED_BYTES:
        raise ValueError('state evidence compressed size exceeds bounds')
    state[MARKER] = {'version': 1, 'codec': 'json-gzip-base64-v1',
                     'raw_sha256': hashlib.sha256(raw).hexdigest(), 'raw_bytes': len(raw),
                     'gzip_sha256': hashlib.sha256(blob).hexdigest(), 'gzip_bytes': len(blob),
                     'payload': base64.b64encode(blob).decode('ascii')}
    return state


# Egress (12/2026): the packed evidence is ~55MB of the ~57MB state and every
# collection, history preflight and history publication read it whole from
# Supabase. Readers now take the payload from a local copy (restored from the
# GitHub Actions cache) when its compressed checksum equals the descriptor in
# the database; otherwise they read it from the database exactly as before.
# The repository is public and pull-request workflows can restore main's
# caches, so the copy is sealed (AES-256-GCM) with the existing offload key,
# which stays in the database; without that key or cipher there is no cache.
CACHE_ENV = 'LP_STATE_EVIDENCE_CACHE'
CACHE_KEEP = 3
SEAL_MAGIC = b'LPSE1\n'
NONCE_BYTES = 12
KEY_TABLE = 'lp_program_private.report_offload_keys'
STATE_TABLE = 'lp_program_private.program_state'
_STATE_COLUMNS = frozenset({'pages', 'run_id', 'updated_at'})
_HEX64 = re.compile('[0-9a-f]{64}')


def _cache_dir():
    value = os.environ.get(CACHE_ENV, '')
    return Path(value) if value else None


def updated_mark(folder):
    """Sibling of the cache folder (never restored with it): written only when
    this run added a payload, so the workflow saves a new cache entry only then."""
    return folder.with_name(folder.name + '.updated')


def cache_cipher(conn):
    """AES-GCM over the single existing offload key, or None (then no cache)."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return None
    if not conn.execute('SELECT to_regclass(%s) IS NOT NULL', (KEY_TABLE,)).fetchone()[0]:
        return None
    rows = conn.execute(f'SELECT key_material FROM {KEY_TABLE} LIMIT 2').fetchall()
    if len(rows) != 1:
        return None
    key = bytes(rows[0][0])
    return AESGCM(key) if len(key) == 32 else None


def _aad(digest):
    return b'lp-state-evidence-cache-v1:' + digest.encode('ascii')


def _payload_matches(payload, meta):
    if type(payload) is not str or type(meta.get('gzip_bytes')) is not int:
        return False
    if len(payload) != 4 * ((meta['gzip_bytes'] + 2) // 3):
        return False
    try:
        blob = base64.b64decode(payload.encode('ascii'), validate=True)
    except (UnicodeError, binascii.Error, ValueError):
        return False
    return len(blob) == meta['gzip_bytes'] and hashlib.sha256(blob).hexdigest() == meta.get('gzip_sha256')


def _cached_payload(folder, cipher, meta):
    digest = meta.get('gzip_sha256')
    if type(digest) is not str or not _HEX64.fullmatch(digest):
        return None
    try:
        sealed = (folder / f'{digest}.bin').read_bytes()
        if not sealed.startswith(SEAL_MAGIC):
            return None
        body = sealed[len(SEAL_MAGIC):]
        payload = cipher.decrypt(body[:NONCE_BYTES], body[NONCE_BYTES:], _aad(digest)).decode('ascii')
    except Exception:
        # Missing, unreadable, tampered or foreign-key copies are all a miss.
        return None
    return payload if _payload_matches(payload, meta) else None


def remember_evidence(packed, conn=None, cipher=None):
    """Best effort: seal a packed state's evidence payload for the next reader.

    Never raises; a missing cache folder, key or cipher only means the next
    reader uses the database. Returns True when a new copy was written.
    """
    folder = _cache_dir()
    meta = packed.get(MARKER) if type(packed) is dict else None
    if folder is None or type(meta) is not dict or not _payload_matches(meta.get('payload'), meta):
        return False
    try:
        cipher = cipher or (cache_cipher(conn) if conn is not None else None)
        if cipher is None:
            return False
        digest = meta['gzip_sha256']
        target = folder / f'{digest}.bin'
        folder.mkdir(parents=True, exist_ok=True)
        if target.exists():
            return False
        nonce = os.urandom(NONCE_BYTES)
        sealed = SEAL_MAGIC + nonce + cipher.encrypt(nonce, meta['payload'].encode('ascii'), _aad(digest))
        temporary = folder / f'.{digest}.tmp'
        temporary.write_bytes(sealed)
        os.replace(temporary, target)
        kept = sorted(folder.glob('*.bin'), key=lambda path: path.stat().st_mtime, reverse=True)
        for old in kept[CACHE_KEEP:]:
            old.unlink()
        updated_mark(folder).write_text(digest, encoding='ascii')
    except Exception:
        return False
    return True


def read_packed_state(conn, columns=()):
    """Read program_state id=1 as (packed data, *columns), or None.

    Same result as ``SELECT data,<columns>``: the evidence payload comes from
    the sealed local copy only when it matches the database descriptor.
    """
    if not set(columns) <= _STATE_COLUMNS:
        raise ValueError('unsupported program_state column')
    extra = ''.join(f',{name}' for name in columns)
    row = conn.execute(f"SELECT data - %s,(data->%s) - 'payload'{extra} FROM {STATE_TABLE} WHERE id=1",
                       (MARKER, MARKER)).fetchone()
    if row is None:
        return None
    data, meta, rest = row[0], row[1], tuple(row[2:])
    if meta is None:
        return (data, *rest)
    if type(data) is not dict or type(meta) is not dict:
        raise ValueError('invalid state evidence descriptor')
    folder = _cache_dir()
    cipher = cache_cipher(conn) if folder is not None else None
    payload = _cached_payload(folder, cipher, meta) if cipher is not None else None
    if payload is None:
        found = conn.execute(f"SELECT data->%s->>'payload' FROM {STATE_TABLE} WHERE id=1 AND data->%s->>'gzip_sha256'=%s",
                             (MARKER, MARKER, meta.get('gzip_sha256'))).fetchone()
        if found is None:
            raise ValueError('state evidence changed while reading')
        payload = found[0]
        if cipher is not None:
            remember_evidence({MARKER: {**meta, 'payload': payload}}, cipher=cipher)
    return ({**data, MARKER: {**meta, 'payload': payload}}, *rest)
