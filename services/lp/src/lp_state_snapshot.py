"""Sealed copy of the stored LP state taken just before each save, and the manual restore.

``lp_program_private.program_state`` is one row with no history, so a wrong save could
not be undone. Before the daily collection saves, a separate step reads that row (data
with its evidence payload, pages, run id) read-only, seals it with the existing offload
key (AES-256-GCM over gzip, the key stays in the private LP database) and writes two files:

* ``state.sealed``: the sealed copy, unreadable without the key;
* ``state.json``: its card: the number of programs and fingerprints only (state, sealed
  file, key id). The repository is public, so nothing else is written in clear text.

The workflow uploads both as the ``lp-state-copy`` artifact (kept 14 days, GitHub removes
it afterwards: no deletion code), downloads it again and compares it before the save step
runs. The run id the copy was taken of is kept only on the runner; the save refuses to
write unless the stored run is still that one.

The restore runs by hand in two runs: ``preview`` shows what would change (counts and
fingerprints) and gives a token; ``restore`` needs that token, the stored state's
fingerprint, the copy and a confirmation word, seals the state it replaces first, then
under the publisher's lock checks the fingerprint, replaces the row in one transaction,
reads it back and compares it with the copy. Any mismatch raises before the commit.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
from pathlib import Path

KIND = 'lp_state_copy_v1'
MAGIC = b'LPSC1\n'
SEALED, CARD = 'state.sealed', 'state.json'
CONFIRM = 'restore-lp-state'
PUBLISHER_LOCK = 728160921
MAX_RAW_BYTES = 512 * 1024 * 1024
_CARD_FIELDS = {'kind', 'programs', 'state_fingerprint', 'sealed_sha256', 'key_id'}
_HEX64 = re.compile('[0-9a-f]{64}')


class SnapshotError(ValueError):
    """Sanitized failure: no key, state content or database value in the message."""


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                          allow_nan=False).encode('utf-8')
    except (TypeError, ValueError):
        raise SnapshotError('state is not canonical JSON') from None


def fingerprint(data, pages, run_id):
    """Fingerprint of a stored state: the same value from the table and from a copy."""
    return _sha(_canonical({'data': data, 'pages': pages, 'run_id': run_id}))


def key_id(key):
    if not isinstance(key, bytes) or len(key) != 32:
        raise SnapshotError('copy key must be 32 bytes')
    return _sha(b'lp-report-offload-key:' + key)[:16]


def _aad(state_fingerprint):
    return f'lp-state-copy:v1:{state_fingerprint}'.encode()


def _programs(data):
    programs = data.get('programs') if isinstance(data, dict) else None
    return len(programs) if isinstance(programs, list) else 0


def seal(row, key):
    """(sealed bytes, card) for one stored row (data, pages, run_id, updated_at)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    data, pages, run_id, updated_at = row
    document = {'kind': KIND, 'run_id': run_id, 'updated_at': str(updated_at), 'data': data, 'pages': pages}
    state = fingerprint(data, pages, run_id)
    nonce = os.urandom(12)
    sealed = MAGIC + nonce + AESGCM(key).encrypt(nonce, gzip.compress(_canonical(document), 9, mtime=0), _aad(state))
    card = {'kind': KIND, 'programs': _programs(data), 'state_fingerprint': state,
            'sealed_sha256': _sha(sealed), 'key_id': key_id(key)}
    return sealed, card


def open_sealed(sealed, card, key):
    """The copy's document, after checking the card, the key, the seal and the fingerprint."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not isinstance(card, dict) or set(card) != _CARD_FIELDS or card['kind'] != KIND:
        raise SnapshotError('copy card is not an LP state copy')
    if not isinstance(sealed, bytes) or _sha(sealed) != card['sealed_sha256'] or not sealed.startswith(MAGIC):
        raise SnapshotError('sealed copy differs from its card')
    if key_id(key) != card['key_id']:
        raise SnapshotError('copy was sealed with another key')
    nonce, body = sealed[len(MAGIC):len(MAGIC) + 12], sealed[len(MAGIC) + 12:]
    try:
        compressed = AESGCM(key).decrypt(nonce, body, _aad(card['state_fingerprint']))
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as handle:
            raw = handle.read(MAX_RAW_BYTES + 1)
    except (InvalidTag, OSError, EOFError):
        raise SnapshotError('sealed copy could not be opened') from None
    if len(raw) > MAX_RAW_BYTES:
        raise SnapshotError('copy exceeds size limit')
    document = json.loads(raw)
    if (not isinstance(document, dict) or document.get('kind') != KIND
            or fingerprint(document['data'], document['pages'], document['run_id']) != card['state_fingerprint']):
        raise SnapshotError('copy content does not match its fingerprint')
    return document


def write_copy(folder, sealed, card):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / SEALED).write_bytes(sealed)
    (folder / CARD).write_text(json.dumps(card, sort_keys=True) + '\n')


def read_copy(folder):
    folder = Path(folder)
    try:
        return (folder / SEALED).read_bytes(), json.loads((folder / CARD).read_text())
    except (OSError, ValueError):
        raise SnapshotError('copy files missing or unreadable') from None


def same_copy(first, second):
    """True when two copy folders (made, and downloaded back) hold the same sealed bytes and card."""
    (a, card_a), (b, card_b) = read_copy(first), read_copy(second)
    return a == b and card_a == card_b and _sha(a) == card_a.get('sealed_sha256')


def take(row, key, folder):
    """Seal ``row`` into ``folder`` and open it again; returns (card, run id the copy is of)."""
    sealed, card = seal(row, key)
    write_copy(folder, sealed, card)
    again, card_again = read_copy(folder)
    if open_sealed(again, card_again, key)['run_id'] != row[2]:
        raise SnapshotError('copy differs after reading it back')
    return card, row[2]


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
        data_json = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        pages_json = json.dumps(pages, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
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
    """The stored state's fingerprint and program count (and its run id, kept off the logs)."""
    row = table.read()
    if row is None:
        raise SnapshotError('no stored state')
    data, pages, run_id, _ = row
    return {'fingerprint': fingerprint(data, pages, run_id), 'programs': _programs(data), 'run_id': run_id}


def preview_token(current_fingerprint, copy_fingerprint):
    return _sha(f'lp-state-restore-preview:{current_fingerprint}:{copy_fingerprint}'.encode())[:16]


def _sha_by_id(data):
    return {p.get('id'): _sha(_canonical(p)) for p in (data or {}).get('programs', []) if isinstance(p, dict)}


def preview(table, copy):
    """What a restore would change, as counts and fingerprints only, and the token restore needs."""
    row = table.read()
    if row is None:
        raise SnapshotError('no stored state')
    data, pages, run_id, _ = row
    now_fp, target = fingerprint(data, pages, run_id), fingerprint(copy['data'], copy['pages'], copy['run_id'])
    before, after = _sha_by_id(data), _sha_by_id(copy['data'])
    pages, after_pages = pages or {}, copy['pages'] or {}
    return {'stored_fingerprint': now_fp, 'copy_fingerprint': target,
            'programs_now': len(before), 'programs_after': len(after),
            'programs_added': len(set(after) - set(before)), 'programs_removed': len(set(before) - set(after)),
            'programs_changed': sum(1 for i in set(before) & set(after) if before[i] != after[i]),
            'pages_now': len(pages), 'pages_after': len(after_pages),
            'pages_changed': sum(1 for p in set(pages) | set(after_pages) if pages.get(p) != after_pages.get(p)),
            'token': preview_token(now_fp, target)}


def restore(table, copy, *, expect_fingerprint, token, confirm, pre_restore_run=None):
    """Replace the stored state with ``copy`` in the caller's transaction: lock, check the
    fingerprint, the preview token and the pre-restore copy, replace, read back, compare."""
    if confirm != CONFIRM:
        raise SnapshotError(f'confirmation word must be {CONFIRM}')
    if not isinstance(expect_fingerprint, str) or not _HEX64.fullmatch(expect_fingerprint):
        raise SnapshotError('expected fingerprint of the stored state is required')
    table.lock()
    before = current(table)
    target = fingerprint(copy['data'], copy['pages'], copy['run_id'])
    if before['fingerprint'] != expect_fingerprint:
        raise SnapshotError('stored state is not the one named; nothing replaced')
    if token != preview_token(before['fingerprint'], target):
        raise SnapshotError('no preview of this copy over this stored state; run preview first')
    if pre_restore_run is not None and pre_restore_run != before['run_id']:
        raise SnapshotError('the state sealed before this restore is not the stored one; nothing replaced')
    if before['fingerprint'] == target:
        raise SnapshotError('stored state already equals this copy; nothing replaced')
    table.replace(copy['data'], copy['pages'], copy['run_id'], before['run_id'])
    after = current(table)
    if after['fingerprint'] != target:
        raise SnapshotError('read-back differs from the copy; the transaction must not commit')
    return {'replaced': {k: before[k] for k in ('fingerprint', 'programs')},
            'restored': {k: after[k] for k in ('fingerprint', 'programs')}}
