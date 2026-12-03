"""Read-only sweep of Korea Investment & Securities public notices for the
employment insurance fund's former lead manager period (2015.7~2023.6).

The board limits one search to 365 days, so each calendar year is read
separately, page by page, without a search word. Every response is retained
with its SHA before parsing, and only titles, dates and notice numbers are
extracted. Rows whose titles mention the fund or private equity terms are
marked as candidates for a later human-reviewed import. Nothing is published
and nothing is written to a database.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import html as html_lib
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

try:
    from .lp_kgrowth_history_replay import _NoRedirect
except ImportError:
    from lp_kgrowth_history_replay import _NoRedirect


LIST_URL = 'https://www.truefriend.com/main/customer/notice/Notice.jsp'
VIEW_CMD = 'TF04ga000002'
LIST_CMD = 'TF04ga000001'
ROWS = 50
MAX_PAGES = 80
LIMIT = 2_000_000
HEADERS = {'User-Agent': 'Mozilla/5.0 (LP official board collector)', 'Accept-Encoding': 'identity',
           'Accept-Language': 'ko-KR,ko;q=0.9'}
_SAFE_HEADERS = ('Content-Type', 'Content-Length', 'Server', 'Date')
_ROW = re.compile(r'<tr\b.*?</tr>', re.I | re.S)
_LINK = re.compile(r'<a\b[^>]*href=["\'][^"\']*Notice\.jsp\?[^"\']*cmd=' + VIEW_CMD
                   + r'[^"\']*?num=(\d{1,9})[^"\']*["\'][^>]*>(.*?)</a>', re.I | re.S)
_JS_LINK = re.compile(r'<a\b[^>]*(?:onclick|href)=["\'][^"\']*?\(\s*["\']?(\d{3,9})["\']?\s*\)[^"\']*["\'][^>]*>(.*?)</a>',
                      re.I | re.S)
_DATE = re.compile(r'(20\d{2})[.\-/](\d{2})[.\-/](\d{2})')
_TAG = re.compile(r'<[^>]+>')
# Title words that make a row worth reading in full: the fund itself, or a
# private equity manager selection the old lead manager would announce.
CANDIDATE_WORDS = ('고용보험', '고용노동부', 'PEF', '사모', '위탁운용', '운용사 선정', '운용사선정',
                   '대체투자', '블라인드', '선정', '기금', '출자')


def listing_url(year, page):
    return f'{LIST_URL}?' + urlencode({
        'cmd': LIST_CMD, 'currentPage': page, 'userRowsPerPage': ROWS, 'searchDate': 'command',
        'fromDate': f'{year}.01.01', 'toDate': f'{year}.12.31', 'searchColumn': 'conTitle', 'searchValue': ''})


def view_url(num):
    return f'{LIST_URL}?' + urlencode({'cmd': VIEW_CMD, 'currentPage': 1, 'num': num})


def _text(fragment):
    return ' '.join(html_lib.unescape(_TAG.sub(' ', fragment)).split())


def parse_rows(html):
    """Return notice rows (num, title, date) found in table rows."""
    rows = []
    for block in _ROW.findall(html):
        found = _LINK.search(block) or _JS_LINK.search(block)
        if not found:
            continue
        title = _text(found[2])
        dates = _DATE.findall(_TAG.sub(' ', block))
        if not title or not dates:
            continue
        year, month, day = dates[-1]
        rows.append({'num': int(found[1]), 'title': title, 'date': f'{year}-{month}-{day}'})
    return rows


def is_candidate(title):
    upper = title.upper()
    return any(word.upper() in upper for word in CANDIDATE_WORDS)


def fetch(url):
    try:
        response = build_opener(_NoRedirect()).open(Request(url, headers=HEADERS), timeout=20)
    except HTTPError as error:
        response = error
    with response:
        kept = {key: response.headers[key] for key in _SAFE_HEADERS if key in response.headers}
        return response.status, response.geturl(), kept, response.read(LIMIT + 1)


def _decode(raw, content_type):
    charset = re.search(r'charset=([\w-]+)', content_type or '', re.I)
    names = [charset[1]] if charset else []
    for name in names + ['utf-8', 'cp949']:
        try:
            return raw.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    raise UnicodeError('목록 응답 문자 인코딩 판독 실패')


def sweep(out, years, acquire=fetch, pause=1.0, max_pages=MAX_PAGES):
    out.mkdir(parents=True, exist_ok=False)
    report = {'channel': 'moel_eif_truefriend', 'checked_at': datetime.now(timezone.utc).isoformat(),
              'years': {}, 'requests': 0, 'published': False, 'database_writes': 0}
    seen = {}
    for year in years:
        state = report['years'][str(year)] = {'pages': [], 'rows': 0, 'complete': False}
        for page in range(1, max_pages + 1):
            url = listing_url(year, page)
            entry = {'page': page, 'url': url}
            state['pages'].append(entry)
            report['requests'] += 1
            try:
                status, final_url, headers, raw = acquire(url)
            except OSError as error:
                entry['transport_error'] = type(error).__name__
                break
            body = raw[:LIMIT]
            name = f'{year}-p{page:02d}.html'
            (out / name).write_bytes(body)
            entry.update(file=name, http_status=status, final_url=final_url, response_headers=headers,
                         bytes=len(body), sha256=hashlib.sha256(body).hexdigest(), truncated=len(raw) > LIMIT)
            if status != 200 or final_url != url or entry['truncated']:
                break
            try:
                rows = parse_rows(_decode(body, headers.get('Content-Type')))
            except UnicodeError as error:
                entry['parse_error'] = str(error)
                break
            in_year = [row for row in rows if row['date'].startswith(f'{year}-')]
            entry.update(row_count=len(rows), in_year=len(in_year))
            fresh = [row for row in in_year if row['num'] not in seen]
            for row in fresh:
                seen[row['num']] = dict(row, year_page=f'{year}:{page}')
            state['rows'] += len(fresh)
            # The board may ignore the requested page size, so the first page
            # sets it; a shorter page or one with nothing new ends the year.
            size = state.setdefault('page_size', len(rows))
            if not fresh or len(rows) < size:
                state['complete'] = bool(rows) or page > 1
                break
            if pause:
                time.sleep(pause)
    notices = sorted(seen.values(), key=lambda row: (row['date'], row['num']))
    candidates = [dict(row, url=view_url(row['num'])) for row in notices if is_candidate(row['title'])]
    report.update(notice_count=len(notices), candidates=candidates)
    (out / 'notices.json').write_text(json.dumps(notices, ensure_ascii=False, indent=2) + '\n')
    (out / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--from-year', type=int, default=2020)
    parser.add_argument('--to-year', type=int, default=2023)
    args = parser.parse_args()
    if not 2015 <= args.from_year <= args.to_year <= 2023:
        parser.error('한국투자증권 주간운용 기간(2015~2023) 안의 연도만 읽는다')
    report = sweep(args.out, range(args.from_year, args.to_year + 1))
    print(json.dumps({key: report[key] for key in ('requests', 'notice_count')}, ensure_ascii=False))
    for year, state in report['years'].items():
        print(json.dumps({'year': year, 'complete': state['complete'], 'rows': state['rows'],
                          'pages': [{k: page.get(k) for k in ('page', 'http_status', 'row_count', 'in_year', 'bytes',
                                                              'parse_error', 'transport_error')}
                                    for page in state['pages']]}, ensure_ascii=False))
    for row in report['candidates']:
        print(json.dumps(row, ensure_ascii=False))


if __name__ == '__main__':
    main()
