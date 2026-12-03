"""Read-only check of one configured institution board's first listing pages.

When the daily collection reports an HTTP error for a board (for example the
SEMA search listing answering 410 Gone), this reads the first page of every
configured search for that one channel, plus the bare listing address without
a search word, and keeps every response body with its SHA, status, final URL
and a few safe headers before any parsing. Only same-host redirects are
followed. Rows are counted with the board's own adapter when the page parses.
Nothing is published and nothing is written to a database.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import html as html_lib
import json
import re
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from .collect_lp_institution_boards import _html, adapter, load_configs, request_headers
except ImportError:
    from collect_lp_institution_boards import _html, adapter, load_configs, request_headers


LIMIT = 3_000_000
_TAG = re.compile(r'<(script|style)\b.*?</\1>|<[^>]+>', re.I | re.S)
_HREF = re.compile(r'href=["\']([^"\'#]{1,300})["\']', re.I)
_TITLE = re.compile(r'<title[^>]*>(.*?)</title>', re.I | re.S)
_SAFE_HEADERS = ('Content-Type', 'Content-Length', 'Server', 'Date', 'Location', 'Retry-After', 'Cache-Control')


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _decode(raw):
    for name in ('utf-8', 'cp949'):
        try:
            return raw.decode(name)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', 'replace')


def describe(raw, link_words=('bbs', 'board', 'notice', 'list')):
    """Title, a short tag-free excerpt and board-like links, for reading in a job log."""
    text = _decode(raw)
    title = _TITLE.search(text)
    excerpt = ' '.join(html_lib.unescape(_TAG.sub(' ', text)).split())[:400]
    links = []
    for href in _HREF.findall(text):
        if any(word in href.lower() for word in link_words) and href not in links:
            links.append(href)
    return {'title': ' '.join(html_lib.unescape(title[1]).split())[:200] if title else '',
            'excerpt': excerpt, 'links': links[:30]}


def first_page_urls(config):
    """The site root, the bare listing address, then page 1 of each configured search."""
    base = config['listing_url']
    root = urlunsplit(urlsplit(base)._replace(path='/', query='', fragment=''))
    urls = [root, base]
    if config.get('search_param') and config.get('page_param'):
        parsed = urlsplit(base)
        for search in config.get('searches', []):
            params = dict(parse_qsl(parsed.query))
            params.update({config['search_param']: search, config['page_param']: '1'})
            urls.append(urlunsplit(parsed._replace(query=urlencode(params))))
    return urls


def fetch(url, referer=None):
    """One request without following redirects; the caller decides on Location."""
    try:
        response = build_opener(_NoRedirect()).open(Request(url, headers=request_headers(referer)), timeout=20)
    except HTTPError as error:
        response = error
    with response:
        kept = {key: response.headers[key][:300] for key in _SAFE_HEADERS if key in response.headers}
        return response.status, response.geturl(), kept, response.read(LIMIT + 1)


def check(out, channel, acquire=fetch, pause=1.0, max_redirects=3):
    configs = load_configs(include_pending=True)
    if channel not in configs:
        raise ValueError('unknown institution board channel')
    config = configs[channel]
    host = urlsplit(config['listing_url']).hostname
    out.mkdir(parents=True, exist_ok=False)
    report = {'channel': channel, 'checked_at': datetime.now(timezone.utc).isoformat(),
              'requests': [], 'published': False, 'database_writes': 0}
    for index, start in enumerate(first_page_urls(config)):
        url, hops = start, []
        entry = {'url': start, 'hops': hops}
        report['requests'].append(entry)
        for _ in range(max_redirects + 1):
            try:
                status, final_url, headers, raw = acquire(url, config['listing_url'])
            except OSError as error:
                entry['transport_error'] = type(error).__name__
                break
            body = raw[:LIMIT]
            name = f'{index:02d}-{len(hops)}.bin'
            (out / name).write_bytes(body)
            hops.append({'url': url, 'file': name, 'http_status': status, 'final_url': final_url,
                         'response_headers': headers, 'bytes': len(body),
                         'sha256': hashlib.sha256(body).hexdigest(), 'truncated': len(raw) > LIMIT,
                         **describe(body)})
            location = headers.get('Location')
            if status in (301, 302, 303, 307, 308) and location:
                nxt = urlsplit(urljoin(url, location))
                if nxt.scheme != 'https' or nxt.hostname != host:
                    entry['stopped'] = 'redirect to another host or scheme'
                    break
                url = urlunsplit(nxt)
                continue
            if status == 200 and not hops[-1]['truncated'] and 'list' in urlsplit(url).path and url != config['listing_url']:
                try:
                    rows = adapter(config).parse_listing(_html(body), url, config)
                    entry['rows'] = len(rows)
                except (ValueError, UnicodeError) as error:
                    entry['parse_error'] = str(error)[:200]
            break
        entry['http_status'] = hops[-1]['http_status'] if hops else None
        if pause:
            time.sleep(pause)
    report['all_ok'] = all(e.get('http_status') == 200 and 'parse_error' not in e for e in report['requests'][1:])
    (out / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--channel', required=True)
    args = parser.parse_args()
    report = check(args.out, args.channel)
    for entry in report['requests']:
        print(json.dumps({key: entry.get(key) for key in ('url', 'http_status', 'rows', 'parse_error',
                                                          'transport_error', 'stopped')}
                         | {'hops': [{k: hop[k] for k in ('url', 'http_status', 'bytes', 'response_headers',
                                                         'title', 'excerpt', 'links')}
                                     for hop in entry['hops']]}, ensure_ascii=False))
    print(json.dumps({'channel': report['channel'], 'all_ok': report['all_ok']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
