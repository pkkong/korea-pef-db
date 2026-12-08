"""Last verified public LP publication, packaged with the deployment.

The runtime only reads a gzip JSON file that was written before deployment.
It never writes it, so a partial or failed live read cannot replace it. The
builder (``python3 lp_last_good.py build``) writes a new file only after the
complete public page set of one publication has been read and verified, and
replaces the previous file atomically.

Only public pages are stored. ``review.html`` and any page name outside the
public pattern are excluded; no review data, evidence or credentials exist in
the file.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

try:
    from .lp_program_data import fetch_lp_program_page
except ImportError:
    from lp_program_data import fetch_lp_program_page

SCHEMA = 'kpef-lp-last-good-v1'
PUBLIC_PAGE = re.compile(r'(?:index|(?:program|institution|selected-gp)-[a-zA-Z0-9_-]+)\.html\Z')
EXCLUDED_PAGES = frozenset({'review.html'})
DEFAULT_PATH = Path(__file__).resolve().parent / 'last_good' / 'lp-public-last-good.json.gz'
MAX_PAGES = 20000
_LINK = re.compile(r'''href\s*=\s*["']([^"'#?]*)''', re.I)
_CACHE: dict[str, object] = {'key': None, 'snapshot': None}
_LOCK = RLock()


class LastGoodError(ValueError):
    pass


def is_public_page(name: str) -> bool:
    return name not in EXCLUDED_PAGES and bool(PUBLIC_PAGE.fullmatch(name))


def page_sha256(html: str) -> str:
    return hashlib.sha256(html.encode('utf-8')).hexdigest()


def content_sha256(page_hashes: dict[str, str]) -> str:
    """Digest of the complete page set: sorted ``name\\0sha256`` lines."""
    return hashlib.sha256('\n'.join(f'{name}\0{page_hashes[name]}' for name in sorted(page_hashes)).encode('utf-8')).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def build_snapshot(run_id: str, pages: dict[str, str], *, published_at: str | None = None, source: str) -> dict:
    """Return a verified snapshot of one publication's public pages."""
    if not isinstance(run_id, str) or not run_id:
        raise LastGoodError('Publication run id is missing')
    public = {}
    for name, html in pages.items():
        if not is_public_page(name):
            continue
        if not isinstance(html, str) or not html:
            raise LastGoodError(f'Empty public page: {name}')
        public[name] = html
    if 'index.html' not in public:
        raise LastGoodError('Publication has no index.html')
    hashes = {name: page_sha256(html) for name, html in public.items()}
    return {
        'schema': SCHEMA,
        'service': 'lp',
        'run_id': run_id,
        'published_at': published_at or None,
        'verified_at': _now(),
        'source': source,
        'page_count': len(public),
        'content_sha256': content_sha256(hashes),
        'pages': {name: {'sha256': hashes[name], 'html': public[name]} for name in sorted(public)},
    }


def verify_snapshot(snapshot: object) -> dict:
    if not isinstance(snapshot, dict) or snapshot.get('schema') != SCHEMA or snapshot.get('service') != 'lp':
        raise LastGoodError('Unsupported LP last-good file')
    run_id = snapshot.get('run_id')
    pages = snapshot.get('pages')
    if not isinstance(run_id, str) or not run_id or not isinstance(pages, dict) or 'index.html' not in pages:
        raise LastGoodError('Incomplete LP last-good file')
    hashes = {}
    for name, entry in pages.items():
        if not is_public_page(name):
            raise LastGoodError(f'Non-public page in LP last-good file: {name}')
        html = entry.get('html') if isinstance(entry, dict) else None
        if not isinstance(html, str) or not html or page_sha256(html) != entry.get('sha256'):
            raise LastGoodError(f'LP last-good page hash mismatch: {name}')
        hashes[name] = entry['sha256']
    if snapshot.get('page_count') != len(pages) or content_sha256(hashes) != snapshot.get('content_sha256'):
        raise LastGoodError('LP last-good content hash mismatch')
    return snapshot


def read_snapshot(path: Path) -> dict:
    with gzip.open(path, 'rb') as handle:
        return verify_snapshot(json.loads(handle.read().decode('utf-8')))


def snapshot_path() -> Path:
    return Path(os.environ.get('LP_LAST_GOOD_PATH') or DEFAULT_PATH)


def load_last_good() -> dict | None:
    """Return the packaged verified snapshot, or None when absent/invalid."""
    path = snapshot_path()
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _LOCK:
        if _CACHE['key'] != key:
            try:
                snapshot = read_snapshot(path)
            except (OSError, ValueError, UnicodeDecodeError, AttributeError):
                snapshot = None
            _CACHE.update(key=key, snapshot=snapshot)
        return _CACHE['snapshot']


def describe(snapshot: dict | None) -> dict | None:
    if not snapshot:
        return None
    return {key: snapshot.get(key) for key in ('run_id', 'content_sha256', 'published_at', 'verified_at', 'page_count')}


def write_snapshot(snapshot: dict, path: Path, *, allow_fewer_pages: bool = False) -> None:
    """Atomically replace ``path``; never shrink an existing verified copy by accident."""
    verify_snapshot(snapshot)
    if path.exists() and not allow_fewer_pages:
        try:
            previous = read_snapshot(path)
        except (OSError, ValueError, UnicodeDecodeError, AttributeError):
            previous = None
        if previous and previous['page_count'] > snapshot['page_count']:
            raise LastGoodError(
                f"New copy has fewer pages ({snapshot['page_count']}) than the existing verified copy "
                f"({previous['page_count']}); keeping the existing copy")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.lp-last-good-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as handle:
            handle.write(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode('utf-8'))
        read_snapshot(Path(temporary))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def linked_pages(html: str) -> set[str]:
    names = set()
    for href in _LINK.findall(html):
        if '://' in href and '//kpef-lp.vercel.app/' not in href:
            continue
        name = href.rsplit('/', 1)[-1]
        if is_public_page(name):
            names.add(name)
    return names


def crawl_public_pages(fetch=fetch_lp_program_page, *, max_pages: int = MAX_PAGES) -> tuple[str, dict[str, str], list[str]]:
    """Read every public page reachable from index.html for one publication.

    Any read failure, invalid page or a run id change mid-crawl aborts the
    crawl. Links that the publication itself does not serve are reported.
    """
    queue = deque(['index.html'])
    seen = {'index.html'}
    pages: dict[str, str] = {}
    missing: list[str] = []
    run_id = None
    while queue:
        name = queue.popleft()
        page = fetch(name)
        if page is None:
            if name == 'index.html':
                raise LastGoodError('Publication has no index.html')
            missing.append(name)
            continue
        if run_id is None:
            run_id = page['run_id']
        elif page['run_id'] != run_id:
            raise LastGoodError('Publication changed during the crawl; retry later')
        pages[name] = page['page_html']
        for link in sorted(linked_pages(page['page_html']) - seen):
            if len(seen) >= max_pages:
                raise LastGoodError('Too many LP pages; refusing a partial copy')
            seen.add(link)
            queue.append(link)
    if fetch('index.html')['run_id'] != run_id:
        raise LastGoodError('Publication changed during the crawl; retry later')
    return run_id, pages, sorted(missing)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Build or check the packaged LP last verified public copy')
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('build', help='write a new verified copy (keeps the existing file on any failure)')
    build.add_argument('--output', type=Path, default=DEFAULT_PATH)
    build.add_argument('--state-json', type=Path,
                       help='read-only export {"run_id","updated_at","pages"} of the published LP state '
                            'instead of crawling the public RPC')
    build.add_argument('--allow-fewer-pages', action='store_true')
    check = sub.add_parser('check', help='verify an existing copy')
    check.add_argument('--path', type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    try:
        if args.command == 'check':
            print(json.dumps(describe(read_snapshot(args.path)), ensure_ascii=False))
            return 0
        if args.state_json:
            state = json.loads(args.state_json.read_text(encoding='utf-8'))
            snapshot = build_snapshot(state.get('run_id'), state.get('pages') or {},
                                      published_at=state.get('updated_at'), source='state-export')
            missing = []
        else:
            run_id, pages, missing = crawl_public_pages()
            snapshot = build_snapshot(run_id, pages, source='public-rpc-crawl')
        write_snapshot(snapshot, args.output, allow_fewer_pages=args.allow_fewer_pages)
    except Exception as error:  # noqa: BLE001 - report the class only; keep the old file
        print(f'FAIL LP last-good copy ({args.command}): {type(error).__name__}: {error}', file=sys.stderr)
        return 1
    print(json.dumps({**describe(snapshot), 'unserved_links': len(missing)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
