"""Say what the public address shows of a stored LP collection run.

Storing and showing are two results. The save job confirms the stored state from the database;
this reads the public list with curl (the site answers 403 to Python's own client name) and
lists, by name:

- stored programs the public list does not show (or shows as withdrawn),
- public programs the stored state does not have: building the site from the database alone
  would lose them,
- recent official notices that were read but became no program, with the reason.

The site is uploaded by hand, so a difference is a warning, not a failed run. An address that
cannot be read is 'not confirmed', never 'the same'. After an upload, --require makes it an
error when one of the named programs is not shown.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
from pathlib import Path

PUBLIC_URL = 'https://theplaybook-kr.pages.dev/lp'
PROGRAM_LINK = re.compile(r'href="(?:/lp/)?program-([A-Za-z0-9_-]+)(?:\.html)?["#?]')
RECENT_DAYS = 45
NOT_A_PROGRAM = '사업 공고 아님'


class NotRead(RuntimeError):
    """The public address gave no usable answer."""


def curl(url: str) -> str:
    result = subprocess.run(['curl', '--silent', '--show-error', '--fail', '--location', '--proto', '=https',
                             '--max-time', '30', '--retry', '2', '--header', 'Cache-Control: no-cache', url],
                            capture_output=True, timeout=120)
    if result.returncode:
        raise NotRead(result.stderr.decode(errors='replace').strip()[:200] or f'curl {result.returncode}')
    return result.stdout.decode('utf-8', errors='replace')


def shown_programs(base: str, get=curl) -> set[str]:
    shown = set(PROGRAM_LINK.findall(get(f'{base}/')))
    if not shown:
        raise NotRead('the public list names no program')
    return shown


def held_notices(growth: dict, publication: dict, today: dt.date, days: int = RECENT_DAYS) -> list[dict]:
    """Recent notices that were read but are in no program, each with why."""
    reasons, other = {}, set()
    for hold in growth.get('extraction_holds', []):
        reasons.setdefault(hold.get('source_url'), []).append(hold['reason'])
    for group in growth.get('candidate_groups', []):
        if group.get('disposition') == NOT_A_PROGRAM:
            other |= {n.get('url') for n in group.get('notices', [])}
    notices = {n['url']: n for n in growth.get('notices', [])}
    rows = []
    for item in growth.get('review', []):
        notice = notices.get(item['url'])
        if notice and item['url'] not in other:
            rows.append({'institution': 'kgrowth', 'title': notice['title'], 'date': notice['date'], 'url': item['url'],
                         'reason': '; '.join(reasons.get(item['url'], []) + [item['reason']])})
    rows += publication.get('held_notices', [])      # the other institutions, once the receipt names them
    since = (today - dt.timedelta(days=days)).isoformat()
    return sorted((r for r in rows if str(r.get('date', '')) >= since), key=lambda r: r['date'], reverse=True)


def compare(check: dict, shown: set[str] | None) -> dict:
    stored = set(check['program_ids'])
    gone = set(check.get('program_aliases', {})) | set(check.get('program_withdrawals', []))
    if shown is None:
        return {'read': False}
    return {'read': True, 'stored': len(stored), 'shown': len(shown),
            'stored_not_shown': sorted(stored - shown), 'shown_not_stored': sorted(shown - stored - gone)}


def markdown(url: str, result: dict, held: list[dict], error: str = '') -> str:
    cell = lambda text: str(text).replace('|', '/').replace('\n', ' ')
    lines = ['', '### 저장한 것과 공개 주소', '']
    if not result['read']:
        lines.append(f'- 확인 못 함: {url} ({cell(error)})')
    else:
        lines.append(f"- 저장 {result['stored']}건, 공개 {result['shown']}건 ({url})")
        for key, label in (('stored_not_shown', '저장됐지만 공개 화면에 없음'),
                           ('shown_not_stored', '공개 화면에만 있음(저장본만으로 지으면 사라짐)')):
            lines.append(f"- {label}: {len(result[key])}건" + (f" — {', '.join(result[key])}" if result[key] else ''))
    lines += ['', f'### 읽었지만 사업으로 나가지 못한 최근 {RECENT_DAYS}일 공고: {len(held)}건', '']
    if held:
        lines += ['| 날짜 | 기관 | 공고 | 까닭 |', '|---|---|---|---|']
        lines += [f"| {r['date']} | {r['institution']} | [{cell(r['title'])}]({r['url']}) | {cell(r['reason'])} |" for r in held]
    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None, get=curl, today: dt.date | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', type=Path, required=True, help='written by verify_lp_publication.py --write-check')
    parser.add_argument('--growth', type=Path, help='kgrowth-collection.json of the same run')
    parser.add_argument('--publication', type=Path, help='publication receipt of the same run')
    parser.add_argument('--url', default=PUBLIC_URL)
    parser.add_argument('--require', nargs='*', default=[], help='programs the public list must show (after an upload)')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--summary', type=Path)
    args = parser.parse_args(argv)
    load = lambda path: json.loads(path.read_text()) if path and path.exists() else {}
    base, error, shown = args.url.rstrip('/'), '', None
    try:
        shown = shown_programs(base, get)
    except (NotRead, OSError, subprocess.SubprocessError) as problem:
        error = str(problem)
    result = compare(load(args.check), shown)
    held = held_notices(load(args.growth), load(args.publication), today or dt.date.today())
    if args.output:
        args.output.write_text(json.dumps({**result, 'url': base, 'held_notices': held}, ensure_ascii=False, indent=1))
    if args.summary:
        with args.summary.open('a') as handle:
            handle.write(markdown(base, result, held, error))
    if not result['read']:
        print(f'::warning title=LP public address not confirmed (확인 못 함)::{base}: {error}')
    for key, label in (('stored_not_shown', 'Stored, not shown'), ('shown_not_stored', 'Shown, not stored')):
        if result.get(key):
            print(f"::warning title={label} ({len(result[key])})::{', '.join(result[key])}")
    for row in held:
        print(f"::warning title=LP notice read, not published (못 나간 공고)::{row['date']} {row['title']}: {row['reason']}")
    missing = [p for p in args.require if not result['read'] or p in result['stored_not_shown'] or p not in shown]
    if missing:
        print(f"::error title=Not shown at the public address::{', '.join(missing)}")
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
