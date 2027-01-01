"""Check that the public LP pages show this collection run.

Two hosts are supported. Without STATIC_LP_URL the Vercel app is checked as before: every
page must say, in its headers, that it was read from the database for this run. With
STATIC_LP_URL the site is plain files, which carry no such headers, so the run is read from
the site's /health.json and each page is checked by its content.

The publication itself has already succeeded when this runs. A failure here means only that
the public screen does not (yet) show it, and the message says so.

With --stored nothing is fetched from a public address: the stored state is read back from
the database and must hold exactly this run (run id, program count and id fingerprint,
aliases, withdrawals, and each page with its expected text).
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


def verify(publication: dict, baseline_ids: set[str], static_url: str = "", *, get=None,
           sleep=None, attempts: int = 3, wait: float = 5) -> dict:
    get, sleep = get or fetch, sleep or time.sleep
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


def stored_verify(check: dict, url: str, *, connect=None) -> dict:
    """Read the stored state back (read only) and compare it with this run's receipt."""
    try:
        from . import lp_stored_publication as stored
    except ImportError:
        import lp_stored_publication as stored
    markers = [(f'program-{program}.html', marker)
               for program, marker in page_checks(check, set(check.get('baseline_ids', [])))]
    with (connect or stored.connect)(url) as conn:
        state = stored.read_state(conn, markers)
    return stored.compare(check, state)


def screen_check(publication: dict, baseline_ids: set[str]) -> dict:
    """The small, public part a later job needs to check the screen: no collection evidence."""
    page_checks(publication, baseline_ids)
    if publication.get('institution_validation_errors') != 0:
        raise AssertionError('Direct institution receipt validation failed; archive retained')
    return {'run_id': publication['run_id'], 'program_ids': publication['program_ids'],
            'programs_sha256': publication.get('programs_sha256'),
            'program_aliases': publication['program_aliases'],
            'program_withdrawals': publication['program_withdrawals'], 'baseline_ids': sorted(baseline_ids)}


def write_result(path: str | None, **value) -> None:
    if path:
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(value, handle, ensure_ascii=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publication', help='publication receipt of this run')
    parser.add_argument('--baseline', help='programs published before this run')
    parser.add_argument('--write-check', help='only check the stored publication and write what the screen check needs')
    parser.add_argument('--check', help='a file written by --write-check (in place of --publication/--baseline)')
    parser.add_argument('--static-url', default=os.environ.get('STATIC_LP_URL', ''))
    parser.add_argument('--upload-result', default='', help='result of the upload job, for the message')
    parser.add_argument('--stored', action='store_true',
                        help='confirm the publication by reading the stored state back from the database '
                             '(SUPABASE_DB_URL), not through a public address')
    parser.add_argument('--result', help='with --stored: where to write matched, mismatched or not_read')
    args = parser.parse_args()
    if args.check:
        with open(args.check) as handle:
            publication = json.load(handle)
        baseline_ids = set(publication.pop('baseline_ids'))
    else:
        if not (args.publication and args.baseline):
            parser.error('--publication and --baseline, or --check, are required')
        with open(args.publication) as handle:
            publication = json.load(handle)
        with open(args.baseline) as handle:
            baseline_ids = {p['id'] for p in json.load(handle)['programs']}
    try:
        check = screen_check({'institution_validation_errors': 0, **publication}, baseline_ids)
    except AssertionError as error:
        # A data problem in the publication itself, not a screen problem.
        print(f'::error title=LP publication incomplete::{error}')
        raise SystemExit(1) from None
    if args.write_check:
        with open(args.write_check, 'w') as handle:
            json.dump(check, handle, ensure_ascii=False)
        print(f"Stored LP publication {check['run_id']} is complete ({len(check['program_ids'])} programs)")
        return
    if args.stored:
        try:
            result = stored_verify(check, os.environ['SUPABASE_DB_URL'])
        except Exception as error:
            differs = type(error).__name__ == 'StoredMismatch'
            # A driver's message can name the server: only its kind goes to the summary.
            write_result(args.result, result='mismatched' if differs else 'not_read',
                         reason=str(error) if differs else type(error).__name__)
            print(f'::error title=LP publication not confirmed in the database::{type(error).__name__}: {error}')
            raise SystemExit(1) from None
        print(f"Stored LP state matches this run {result['run_id']} ({result['programs']} programs, "
              f"fingerprint {result['fingerprint'][:16]}, stored {result['updated_at']})")
        # Withdrawn programs whose original changed or could not be matched: counts and ids, never silent.
        try:
            from . import lp_program_withdrawals as withdrawals
        except ImportError:
            import lp_program_withdrawals as withdrawals
        checks = result.get('program_withdrawal_checks') or {}
        if checks.get('changed'):
            print(f"::warning title=LP withdrawn program original changed ({len(checks['changed'])})::"
                  + ', '.join(checks['changed']) + ' - 다시 검토 필요, 내린 상태 유지')
        if checks.get('unchecked'):
            print(f"::warning title=LP withdrawn program not matched with an original ({len(checks['unchecked'])})::"
                  + ', '.join(checks['unchecked']))
        # Stored, but these programs kept their previous version: a fact would have disappeared.
        # Longest-kept first, with the number of days once it is more than one.
        try:
            from . import lp_fact_guard as fact_guard
        except ImportError:
            import lp_fact_guard as fact_guard
        for line in fact_guard.kept_lines(result.get('kept_previous_facts', []), result['updated_at']):
            print(line)
        # The morning list, for the run summary after the save result (internal: never on a public page).
        write_result(args.result, result='matched', run_id=result['run_id'], programs=result['programs'],
                     kept_markdown=fact_guard.summary_markdown(result.get('kept_previous_facts', [])) + '\n'
                     + withdrawals.summary_markdown(checks) + '\n')
        return
    try:
        result = verify(publication, baseline_ids, args.static_url.strip())
    except Exception as error:
        where = args.static_url.strip() or VERCEL_URL
        upload = f' Upload job: {args.upload_result}.' if args.upload_result else ''
        print(f'::error title=LP published, screen check failed::The publication is stored; '
              f'{where} does not show it yet.{upload} {type(error).__name__}: {error}')
        raise SystemExit(1) from None
    print(f"Published LP page matches this collection run ({result['host']}, {result['pages']} pages)")


if __name__ == '__main__':
    sys.exit(main())
