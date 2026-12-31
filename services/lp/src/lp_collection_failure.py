"""A collector's failure report: that institution's error, never '공고 0건'.

When a collector cannot read its source, it still writes its output file with no notices and an
``error``, so the publication keeps that institution's stored data and records the error and time,
while the other institutions are saved. The raw response that failed to parse is kept only by its
fingerprint in the report; a copy goes to a separate file the workflow moves to private storage.

That copy has e-mail addresses and phone numbers masked (a public board can still carry a
contact), the HTML otherwise as received. The report keeps the original's fingerprint, size, status
code, final address, received time and page title, and says the kept file is a masked copy.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

MAX_KEPT_BYTES = 4 * 1024 * 1024
MASK = b'[contact masked]'
CONTACTS = (
    re.compile(rb'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+'),
    re.compile(rb'(?<![0-9])0[0-9]{1,2}[-.)\s][0-9]{3,4}[-.\s][0-9]{4}(?![0-9])'),
    re.compile(rb'(?<![0-9])01[016789]-?[0-9]{3,4}-?[0-9]{4}(?![0-9])'),
    re.compile(rb'(?<![0-9])1[5-9][0-9]{2}-[0-9]{4}(?![0-9])'),
)
TITLE = re.compile(rb'<title[^>]*>(.*?)</title>', re.I | re.S)


def mask_contacts(raw: bytes) -> tuple[bytes, int]:
    """The response with every e-mail address and phone number replaced, and how many were."""
    count = 0
    for pattern in CONTACTS:
        raw, found = pattern.subn(MASK, raw)
        count += found
    return raw, count


CHARSET = re.compile(rb'<meta[^>]+charset=["\']?([A-Za-z0-9_-]+)', re.I)


def page_title(raw: bytes) -> str:
    """The page's <title>, read in the charset the page declares (EUC-KR/cp949 boards included)."""
    found = TITLE.search(raw[:65536])
    if not found:
        return ''
    declared = CHARSET.search(raw[:65536])
    encodings = [declared[1].decode('ascii').lower()] if declared else []
    encodings += ['utf-8', 'cp949']
    for encoding in encodings:
        if encoding in ('euc-kr', 'ks_c_5601-1987'):
            encoding = 'cp949'
        try:
            text = found[1].decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
        return re.sub(r'\s+', ' ', text).strip()[:200]
    return re.sub(r'\s+', ' ', found[1].decode('utf-8', 'replace')).strip()[:200]


class LastResponse:
    """Wraps a fetch function and remembers the last official response it returned."""

    def __init__(self, fetch):
        self.fetch, self.url, self.raw, self.meta, self.received_at = fetch, None, None, {}, None

    def __call__(self, url, *args, **kwargs):
        raw = self.fetch(url, *args, **kwargs)
        self.url, self.raw = url, raw if isinstance(raw, (bytes, bytearray)) else None
        # A fetch function may say the status code and final address of its last response.
        meta = getattr(self.fetch, 'last', None)
        self.meta = dict(meta) if isinstance(meta, dict) else {}
        self.received_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        return raw


def report(checked_at: str, error: BaseException, last: LastResponse | None = None,
           response_path: Path | None = None, **empty) -> dict:
    """The failure report; writes the last raw response to `response_path` when one is given."""
    value = {'checked_at': checked_at, 'notices': [], 'programs': [], 'holds': [],
             'error': f'{type(error).__name__}: {error}'[:500], **empty}
    if last is not None and last.raw is not None:
        raw = bytes(last.raw)
        kept = bool(response_path) and len(raw) <= MAX_KEPT_BYTES
        value['failed_response'] = {
            'url': last.url, 'final_url': last.meta.get('final_url') or last.url, 'status': last.meta.get('status'),
            'received_at': last.received_at, 'title': page_title(raw),
            'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw), 'kept': kept}
        if kept:
            masked, count = mask_contacts(raw)
            value['failed_response'].update(kept_copy='contacts masked', masked_contacts=count)
            response_path.parent.mkdir(parents=True, exist_ok=True)
            response_path.write_bytes(b'<!-- contacts masked copy of sha256 ' + raw_hash(raw) + b' -->\n' + masked)
    return value


def raw_hash(raw: bytes) -> bytes:
    return hashlib.sha256(raw).hexdigest().encode()


def write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False) + '\n')
    temporary.replace(path)
