"""Check that the public LP pages show this collection run.

Two hosts are supported. Without STATIC_LP_URL the Vercel app is checked as before: every
page must say, in its headers, that it was read from the database for this run. With
STATIC_LP_URL the site is plain files, which carry no such headers, so the run is read from
the site's /health.json and each page is checked by its content.

The publication itself has already succeeded when this runs. A failure here means only that
the public screen does not (yet) show it, and the message says so.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

VERCEL_URL = 'https://kpef-lp.vercel.app'
USER_AGENT = 'kpef-lp-publication-check'


class ScreenMismatch(AssertionError):
    """The publication is stored, but the public screen does not show it."""


def page_checks(publication: dict, baseline_ids: set[str]) -> list[tuple[str, str]]:
    """(program id, text the page must contain) for every page this run must serve."""
    ids = publication['program_ids']
    # A merged duplicate keeps its URL as an alias page of the kept program.
    aliases = publication['program_aliases']
    # A reviewed scope error keeps its URL as a withdrawal notice page.
    withdrawn = publication['program_withdrawals']
    if not baseline_ids <= set(ids) | set(aliases) | set(withdrawn):
        raise AssertionError('Previously published LP programs must be retained')
    return ([(i, '진행 일정') for i in ids] + [(old, f'program-{new}.html') for old, new in aliases.items()]
            + [(i, f'data-program-withdrawn="{i}"') for i in withdrawn])


def fetch(url: str) -> tuple[dict, str]:
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(request, timeout=30) as response:
        return {k.lower(): v for k, v in response.headers.items()}, response.read().decode('utf-8')


def _retry(check, attempts: int, wait: float, sleep):
    for attempt in range(attempts):
        try:
            return check()
        except Exception:
            if attempt == attempts - 1:
                raise
            sleep(wait)


def verify(publication: dict, baseline_ids: set[str], static_url: str = '', *, get=fetch,
           sleep=time.sleep, attempts: int = 3, wait: float = 5) -> dict:
    expected = publication['run_id']
    checks = page_checks(publication, baseline_ids)
    base = (static_url or VERCEL_URL).rstrip('/')
    if static_url:
        def identity():
            _headers, body = get(f'{base}/health.json')
            shown = json.loads(body).get('run_id')
            if shown != expected:
                raise ScreenMismatch(f'Static LP site still shows run {shown}; this run is {expected}. '
                                     'Upload the new files (deploy) and check again.')
            return shown
        _retry(identity, attempts, wait, sleep)

    for program_id, marker in checks:
        url = f'{base}/program-{program_id}.html'

        def page():
            headers, body = get(url)
            if not static_url:
                if headers.get('x-lp-data-source') != 'supabase' or headers.get('x-lp-run') != expected:
                    raise ScreenMismatch(f'{url} is not served from this run')
            if marker not in body:
                raise ScreenMismatch(f'{url} lacks {marker!r}')
        _retry(page, attempts, wait, sleep)
    return {'host': 'static' if static_url else 'vercel', 'url': base, 'run_id': expected, 'pages': len(checks)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publication', required=True)
    parser.add_argument('--baseline', required=True)
    parser.add_argument('--static-url', default=os.environ.get('STATIC_LP_URL', ''))
    args = parser.parse_args()
    with open(args.publication) as handle:
        publication = json.load(handle)
    with open(args.baseline) as handle:
        baseline_ids = {p['id'] for p in json.load(handle)['programs']}
    try:
        page_checks(publication, baseline_ids)
    except AssertionError as error:
        # A data problem in the publication itself, not a screen problem.
        print(f'::error title=LP publication incomplete::{error}')
        raise SystemExit(1) from None
    try:
        result = verify(publication, baseline_ids, args.static_url.strip())
    except Exception as error:
        where = args.static_url.strip() or VERCEL_URL
        print(f'::error title=LP published, screen check failed::The publication is stored; '
              f'{where} does not show it yet. {type(error).__name__}: {error}')
        raise SystemExit(1) from None
    print(f"Published LP page matches this collection run ({result['host']}, {result['pages']} pages)")


if __name__ == '__main__':
    sys.exit(main())
