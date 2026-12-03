"""Read-only sweep of the Government Employees Pension Service press-release board.

The GEPS notice board (`notiCommunication_notice_center`) only carries the 2024
domestic blind PE selection, and its numbering breaks off in 2022, while a web
search found a PE manager selection result on the press-release board
(`notiCommunication_news`). This walks that board's listing newest first until
the rows are older than the requested start year, plus page 1.. of a few title
searches, keeping every response with its SHA before parsing. Only titles,
dates and post numbers are extracted. Rows whose titles mention private equity
or manager selection are candidates; their detail pages (and, when the body is
short, the first attachment) are read and a short text excerpt is logged for a
human decision. Nothing is published and nothing is written to a database.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import html as html_lib
import json
from pathlib import Path
import re
import time
from urllib.parse import urlencode, urljoin, urlsplit

try:
    from .collect_lp_institution_boards import Session, attachment_text
    from .collect_shared_lp_notices import decode_html
except ImportError:
    from collect_lp_institution_boards import Session, attachment_text
    from collect_shared_lp_notices import decode_html


BASE = 'https://www.geps.or.kr'
LIST_PATH = '/notiCommunication_news'
CONFIG = {'institution_id': 'geps', 'listing_url': BASE + LIST_PATH}
SEARCHES = ('PEF', '사모', '블라인드', '위탁운용', '운용사')
CANDIDATE_WORDS = ('PEF', '사모', '블라인드', '위탁운용', '운용사', '대체투자', '출자')
MAX_PAGES = 120
MAX_SEARCH_PAGES = 15
MAX_DETAILS = 25
_ROW = re.compile(r'<(tr|li)\b.*?</\1>', re.I | re.S)
_LINK = re.compile(r'<a\b[^>]*href=["\']([^"\']*' + LIST_PATH + r'/(\d{1,9})[^"\']*)["\'][^>]*>(.*?)</a>', re.I | re.S)
_DATE = re.compile(r'(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})')
_TAG = re.compile(r'<(script|style)\b.*?</\1>|<[^>]+>', re.I | re.S)
_FILE = re.compile(r'<a\b[^>]*href=["\']([^"\']*/comm/getFile\?[^"\']*)["\'][^>]*>(.*?)</a>', re.I | re.S)
_VIEW = re.compile(r'<div\b[^>]*class=["\'][^"\']*\bviewCtn\b[^"\']*["\'][^>]*>(.*)', re.I | re.S)


def text(fragment):
    return ' '.join(html_lib.unescape(_TAG.sub(' ', fragment)).split())


def listing_url(page, word=None):
    params = {'curPage': page}
    if word:
        params = {'srchKey': 'sj', 'srchText': word, 'curPage': page}
    return BASE + LIST_PATH + '?' + urlencode(params)


def parse_rows(html):
    """Return (num, title, date) for each table row or list item linking a post."""
    rows, seen = [], set()
    for match in _ROW.finditer(html):
        block = match.group(0)
        found = _LINK.search(block)
        if not found or found[2] in seen:
            continue
        title = text(found[3])
        dates = _DATE.findall(text(block))
        if not title or not dates:
            continue
        year, month, day = dates[-1]
        seen.add(found[2])
        rows.append({'num': int(found[2]), 'title': title, 'date': f'{year}-{int(month):02d}-{int(day):02d}'})
    return rows


def is_candidate(title):
    upper = title.upper()
    return any(word.upper() in upper for word in CANDIDATE_WORDS)


def parse_detail(html, url):
    """Title, date, body text and attachment links from one press release page."""
    body = _VIEW.search(html)
    content = text(body[1])[:6000] if body else ''
    files = []
    for href, name in _FILE.findall(html):
        target = urljoin(url, html_lib.unescape(href))
        if urlsplit(target).hostname == 'www.geps.or.kr':
            files.append({'url': target, 'name': text(name)})
    dates = _DATE.findall(text(html[:body.start()] if body else html))
    title = text(re.search(r'<h6\b[^>]*>(.*?)</h6>', html, re.I | re.S)[1]) if re.search(r'<h6\b', html, re.I) else ''
    return {'title': title, 'date': '-'.join((dates[-1][0], f'{int(dates[-1][1]):02d}', f'{int(dates[-1][2]):02d}')) if dates else '',
            'body': content, 'attachments': files}


def _keep(out, name, raw, entry):
    (out / name).write_bytes(raw)
    entry.update(file=name, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())


def sweep(out, from_year, acquire=None, pause=1.0, max_pages=MAX_PAGES, searches=SEARCHES, read_details=True):
    acquire = acquire or Session(CONFIG)
    out.mkdir(parents=True, exist_ok=False)
    report = {'channel': 'geps_news', 'checked_at': datetime.now(timezone.utc).isoformat(), 'from_year': from_year,
              'listing': {'pages': [], 'complete': False}, 'searches': {}, 'requests': 0,
              'published': False, 'database_writes': 0}
    seen = {}

    def walk(state, word, limit):
        for page in range(1, limit + 1):
            url = listing_url(page, word)
            entry = {'page': page, 'url': url}
            state['pages'].append(entry)
            report['requests'] += 1
            try:
                raw = acquire(url, CONFIG['listing_url'])
            except (OSError, ValueError) as error:
                entry['error'] = f'{type(error).__name__}: {str(error)[:200]}'
                return
            _keep(out, f'{word or "all"}-p{page:03d}.html'.replace('/', '_'), raw, entry)
            html = decode_html(raw)
            rows = parse_rows(html)
            entry['row_count'] = len(rows)
            if not rows:
                entry['excerpt'] = text(html)[:400]
                entry['links'] = sorted(set(re.findall(r'href=["\']([^"\'#]{1,200})["\']', html)))[:40]
            fresh = [row for row in rows if row['num'] not in seen]
            for row in fresh:
                seen[row['num']] = dict(row, found_by=word or 'listing')
            if rows:
                entry['oldest'] = min(row['date'] for row in rows)
            if not rows or not fresh:
                state['complete'] = True
                return
            if not word and entry['oldest'] < f'{from_year}-01-01':
                state['complete'] = True
                return
            if pause:
                time.sleep(pause)

    walk(report['listing'], None, max_pages)
    for word in searches:
        state = report['searches'][word] = {'pages': [], 'complete': False}
        walk(state, word, MAX_SEARCH_PAGES)
    notices = sorted(seen.values(), key=lambda row: (row['date'], row['num']))
    candidates = [dict(row, url=f'{BASE}{LIST_PATH}/{row["num"]}') for row in notices
                  if is_candidate(row['title']) and row['date'] >= f'{from_year}-01-01']
    if read_details:
        for index, row in enumerate(candidates[:MAX_DETAILS]):
            report['requests'] += 1
            try:
                raw = acquire(row['url'], CONFIG['listing_url'])
                _keep(out, f'detail-{row["num"]}.html', raw, row)
                detail = parse_detail(decode_html(raw), row['url'])
                # Keep the listing title; the page's first heading can be a menu label.
                row.update({('detail_title' if key == 'title' else key): value for key, value in detail.items()})
                if len(row['body']) < 300 and row['attachments']:
                    first = row['attachments'][0]
                    data = acquire(first['url'], row['url'])
                    _keep(out, f'detail-{row["num"]}-file1.bin', data, first)
                    first['text'] = ' '.join(attachment_text(data, first['name']).split())[:6000]
            except (OSError, ValueError) as error:
                row['error'] = f'{type(error).__name__}: {str(error)[:200]}'
            if pause:
                time.sleep(pause)
    report.update(notice_count=len(notices), candidates=candidates)
    (out / 'notices.json').write_text(json.dumps(notices, ensure_ascii=False, indent=2) + '\n')
    (out / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--from-year', type=int, default=2020)
    args = parser.parse_args()
    if not 2015 <= args.from_year <= 2026:
        parser.error('from-year must be between 2015 and 2026')
    report = sweep(args.out, args.from_year)
    print(json.dumps({key: report[key] for key in ('requests', 'notice_count')}, ensure_ascii=False))
    for name, state in [('listing', report['listing'])] + list(report['searches'].items()):
        print(json.dumps({'walk': name, 'complete': state['complete'],
                          'pages': [{k: p.get(k) for k in ('page', 'row_count', 'oldest', 'bytes', 'error', 'excerpt', 'links')}
                                    for p in state['pages']]}, ensure_ascii=False))
    for row in report['candidates']:
        print(json.dumps(row, ensure_ascii=False))


if __name__ == '__main__':
    main()
