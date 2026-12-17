"""Encrypted LP report archives kept as GitHub release assets (S-2, 2026-12-04).

The repository is public, so every report is sealed with AES-256-GCM before it
leaves the runner. The 32-byte key lives only in the private LP database
(``lp_program_private.report_offload_keys``), next to the locator stubs that
point at the assets; nothing readable is published.

Injected transport: (method, url, headers, body, max_bytes, timeout) ->
(status_code, response_headers_dict, response_bytes). Redirects are never
followed automatically; asset downloads follow exactly one redirect to a GitHub
object host without the Authorization header.

This module never changes a database and never deletes an asset.
"""
from __future__ import annotations
import gzip
import hashlib
import io
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit, quote
from urllib.request import Request, HTTPRedirectHandler, build_opener

MARKER = '_lp_report_offload'
CODEC = 'json-gzip-aesgcm-v1'
MAGIC = b'LPRO1\n'
RELEASE_TAG = 'lp-report-archive'
MAX_RAW_BYTES = 512 * 1024 * 1024
MAX_BLOB_BYTES = 200 * 1024 * 1024
MAX_CONTROL_BYTES = 4 * 1024 * 1024
TIMEOUT = 120
API = 'https://api.github.com'
UPLOADS = 'https://uploads.github.com'
_OBJECT_HOSTS = ('objects.githubusercontent.com', 'release-assets.githubusercontent.com',
                 'github-releases.githubusercontent.com')
_FIELDS = {'version', 'codec', 'key_id', 'raw_sha256', 'raw_bytes', 'blob_sha256', 'blob_bytes',
           'repository', 'release_tag', 'asset_name', 'asset_id'}
_RUN = r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}'
RELEASE_BODY = ('Encrypted private LP collection report archives (AES-256-GCM). '
                'Not readable without the key held in the private LP database. '
                'Do not delete: database locator stubs point at these assets.')


class OffloadError(ValueError):
    """Sanitized failure: callers keep the original database report."""


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def key_id(key):
    if not isinstance(key, bytes) or len(key) != 32:
        raise OffloadError('offload key must be 32 bytes')
    return _sha(b'lp-report-offload-key:' + key)[:16]


def new_key():
    return os.urandom(32)


def canonical(report):
    try:
        from services.lp.src.lp_report_archive import _canonical, ArchiveError
    except ImportError:  # publisher runs with services/lp/src as its import root
        from lp_report_archive import _canonical, ArchiveError
    try:
        return _canonical(report)
    except ArchiveError:
        raise OffloadError('report is not canonical JSON') from None


def _aad(run_id, raw_sha):
    return f'lp-report-offload:v1:{run_id}:{raw_sha}'.encode()


def seal(run_id, report, key):
    """Return (blob, descriptor) for one report. Descriptor lacks location."""
    if not isinstance(run_id, str) or not re.fullmatch(_RUN, run_id):
        raise OffloadError('invalid run id')
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = canonical(report)
    if len(raw) > MAX_RAW_BYTES:
        raise OffloadError('report exceeds offload size limit')
    raw_sha = _sha(raw)
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    nonce = os.urandom(12)
    blob = MAGIC + nonce + AESGCM(key).encrypt(nonce, compressed, _aad(run_id, raw_sha))
    if len(blob) > MAX_BLOB_BYTES:
        raise OffloadError('sealed report exceeds asset size limit')
    return blob, {'version': 1, 'codec': CODEC, 'key_id': key_id(key), 'raw_sha256': raw_sha,
                  'raw_bytes': len(raw), 'blob_sha256': _sha(blob), 'blob_bytes': len(blob),
                  'asset_name': f'{run_id}-{raw_sha[:16]}.bin'}


def open_blob(run_id, blob, descriptor, key):
    """Decrypt and fully verify one asset; returns the original report object."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
    if not isinstance(blob, bytes) or len(blob) != descriptor['blob_bytes'] or _sha(blob) != descriptor['blob_sha256']:
        raise OffloadError('asset checksum mismatch')
    if key_id(key) != descriptor['key_id'] or not blob.startswith(MAGIC):
        raise OffloadError('asset key or format mismatch')
    nonce, sealed = blob[len(MAGIC):len(MAGIC) + 12], blob[len(MAGIC) + 12:]
    try:
        compressed = AESGCM(key).decrypt(nonce, sealed, _aad(run_id, descriptor['raw_sha256']))
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as handle:
            raw = handle.read(descriptor['raw_bytes'] + 1)
    except (InvalidTag, OSError, EOFError):
        raise OffloadError('asset decryption failed') from None
    if len(raw) != descriptor['raw_bytes'] or _sha(raw) != descriptor['raw_sha256']:
        raise OffloadError('restored report checksum mismatch')
    report = json.loads(raw)
    if canonical(report) != raw:
        raise OffloadError('restored report is not canonical')
    return report


def make_stub(run_id, descriptor, *, repository, asset_id):
    meta = dict(descriptor, repository=repository, release_tag=RELEASE_TAG, asset_id=asset_id)
    stub = {MARKER: meta}
    validate_stub(stub, run_id)
    return stub


def is_offload_stub(value):
    return isinstance(value, dict) and set(value) == {MARKER}


def validate_stub(stub, run_id=None):
    if not is_offload_stub(stub):
        raise OffloadError('not an offload locator')
    meta = stub[MARKER]
    if not isinstance(meta, dict) or set(meta) != _FIELDS:
        raise OffloadError('invalid offload locator schema')
    if meta['version'] != 1 or meta['codec'] != CODEC or meta['release_tag'] != RELEASE_TAG:
        raise OffloadError('unsupported offload format')
    for field in ('raw_sha256', 'blob_sha256'):
        if not isinstance(meta[field], str) or not re.fullmatch('[0-9a-f]{64}', meta[field]):
            raise OffloadError('invalid offload checksum')
    if not isinstance(meta['key_id'], str) or not re.fullmatch('[0-9a-f]{16}', meta['key_id']):
        raise OffloadError('invalid offload key id')
    for field, limit in (('raw_bytes', MAX_RAW_BYTES), ('blob_bytes', MAX_BLOB_BYTES), ('asset_id', 2**53)):
        if type(meta[field]) is not int or not 0 < meta[field] <= limit:
            raise OffloadError('invalid offload size or id')
    if not isinstance(meta['repository'], str) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', meta['repository']):
        raise OffloadError('invalid offload repository')
    match = re.fullmatch(f'({_RUN})-([0-9a-f]{{16}})\\.bin', meta['asset_name'] if isinstance(meta['asset_name'], str) else '')
    if not match or match.group(2) != meta['raw_sha256'][:16] or (run_id is not None and match.group(1) != run_id):
        raise OffloadError('offload asset name does not match run')
    return meta


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _transport(method, url, headers, body, max_bytes, timeout):
    request = Request(url, data=body, headers=headers, method=method)
    try:
        response = build_opener(_NoRedirect()).open(request, timeout=timeout)
    except HTTPError as error:
        response = error
    try:
        with response:
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise OffloadError('release response exceeds limit')
            return response.code, dict(response.headers.items()), raw
    except OffloadError:
        raise
    except Exception:
        raise OffloadError('release transport failed') from None


class ReleaseStore:
    """Upload/download sealed assets on one release of one repository."""

    def __init__(self, repository, token, transport=None, release_tag=RELEASE_TAG, release_name=None, release_body=None):
        if not isinstance(release_tag, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', release_tag):
            raise OffloadError('invalid release tag')
        self.release_tag = release_tag
        self._release_name = release_name or 'LP report archive (encrypted)'
        self._release_body = release_body or RELEASE_BODY
        if not isinstance(repository, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
            raise OffloadError('invalid repository')
        if not isinstance(token, str) or not token or re.search(r'[\x00-\x20\x7f]', token):
            raise OffloadError('release credentials unavailable')
        self.repository, self._token = repository, token
        self._transport = transport or _transport

    def _call(self, method, url, body=None, limit=MAX_CONTROL_BYTES, extra=None, auth=True):
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                   'User-Agent': 'kpef-lp-report-offload'}
        if auth:
            headers['Authorization'] = 'Bearer ' + self._token
        if extra:
            headers.update(extra)
        try:
            status, response_headers, raw = self._transport(method, url, headers, body, limit, TIMEOUT)
        except OffloadError:
            raise
        except Exception:
            raise OffloadError('release request failed') from None
        if type(status) is not int or not isinstance(raw, bytes):
            raise OffloadError('invalid release response')
        return status, response_headers or {}, raw

    def _json(self, method, path, payload=None, ok=(200,)):
        body = None if payload is None else json.dumps(payload).encode()
        status, _, raw = self._call(method, API + path, body, extra={'Content-Type': 'application/json'} if body else None)
        if status not in ok:
            raise OffloadError(f'release API {method} failed (HTTP {status})')
        return json.loads(raw) if raw else None

    def ensure_release(self):
        path = f'/repos/{self.repository}/releases/tags/{self.release_tag}'
        status, _, raw = self._call('GET', API + path)
        if status == 200:
            release = json.loads(raw)
        elif status == 404:
            release = self._json('POST', f'/repos/{self.repository}/releases', {
                'tag_name': self.release_tag, 'name': self._release_name, 'body': self._release_body,
                'prerelease': True, 'make_latest': 'false'}, ok=(201,))
        else:
            raise OffloadError(f'release lookup failed (HTTP {status})')
        if not isinstance(release, dict) or type(release.get('id')) is not int or release.get('tag_name') != self.release_tag:
            raise OffloadError('unexpected release payload')
        return release

    def find_asset(self, release_id, name):
        page = 1
        while page <= 50:
            assets = self._json('GET', f'/repos/{self.repository}/releases/{release_id}/assets?per_page=100&page={page}')
            if not isinstance(assets, list):
                raise OffloadError('unexpected asset listing')
            for asset in assets:
                if isinstance(asset, dict) and asset.get('name') == name:
                    return asset
            if len(assets) < 100:
                return None
            page += 1
        raise OffloadError('asset listing exceeds bounded size')

    def upload(self, release_id, name, blob):
        """Upload once; an existing same-name asset is reused only if identical."""
        existing = self.find_asset(release_id, name)
        if existing:
            if existing.get('size') == len(blob) and self.download(existing['id'], len(blob)) == blob:
                return existing['id']
            raise OffloadError('different asset already uploaded under this name')
        url = f'{UPLOADS}/repos/{self.repository}/releases/{release_id}/assets?name={quote(name)}'
        status, _, raw = self._call('POST', url, blob, extra={'Content-Type': 'application/octet-stream'})
        if status != 201:
            raise OffloadError(f'asset upload failed (HTTP {status})')
        asset = json.loads(raw)
        if not isinstance(asset, dict) or type(asset.get('id')) is not int or asset.get('name') != name or asset.get('size') != len(blob):
            raise OffloadError('unexpected upload payload')
        return asset['id']

    def download(self, asset_id, expected_bytes):
        if type(asset_id) is not int or asset_id <= 0:
            raise OffloadError('invalid asset id')
        url = f'{API}/repos/{self.repository}/releases/assets/{asset_id}'
        status, headers, raw = self._call('GET', url, limit=expected_bytes, extra={'Accept': 'application/octet-stream'})
        if status in (301, 302, 303, 307, 308):
            location = {k.lower(): v for k, v in headers.items()}.get('location', '')
            parts = urlsplit(location)
            if parts.scheme != 'https' or parts.hostname not in _OBJECT_HOSTS:
                raise OffloadError('asset redirect to unexpected host')
            status, _, raw = self._call('GET', location, limit=expected_bytes,
                                        extra={'Accept': 'application/octet-stream'}, auth=False)
        if status != 200:
            raise OffloadError(f'asset download failed (HTTP {status})')
        return raw
