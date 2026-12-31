"""A collector's failure report: that institution's error, never '공고 0건'.

When a collector cannot read its source, it still writes its output file with no notices and an
``error``, so the publication keeps that institution's stored data and records the error and time,
while the other institutions are saved. The raw response that failed to parse is kept only by its
fingerprint in the report; its bytes go to a separate file the workflow keeps privately.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

MAX_KEPT_BYTES = 4 * 1024 * 1024


class LastResponse:
    """Wraps a fetch function and remembers the last official response it returned."""

    def __init__(self, fetch):
        self.fetch, self.url, self.raw = fetch, None, None

    def __call__(self, url, *args, **kwargs):
        raw = self.fetch(url, *args, **kwargs)
        self.url, self.raw = url, raw if isinstance(raw, (bytes, bytearray)) else None
        return raw


def report(checked_at: str, error: BaseException, last: LastResponse | None = None,
           response_path: Path | None = None, **empty) -> dict:
    """The failure report; writes the last raw response to `response_path` when one is given."""
    value = {'checked_at': checked_at, 'notices': [], 'programs': [], 'holds': [],
             'error': f'{type(error).__name__}: {error}'[:500], **empty}
    if last is not None and last.raw is not None:
        raw = bytes(last.raw)
        value['failed_response'] = {'url': last.url, 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
                                    'kept': bool(response_path) and len(raw) <= MAX_KEPT_BYTES}
        if value['failed_response']['kept']:
            response_path.parent.mkdir(parents=True, exist_ok=True)
            response_path.write_bytes(raw)
    return value


def write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False) + '\n')
    temporary.replace(path)
