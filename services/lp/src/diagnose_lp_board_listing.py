"""Read-only check of one configured institution board's first listing pages.

When the daily collection reports an HTTP error for a board (for example the
SEMA search listing answering 410 Gone), this reads the first page of every
configured search for that one channel, plus the bare listing address without
a search word, and keeps every response body with its SHA, status, final URL
and a few safe headers before any parsing. Only same-host redirects are
followed. Rows are counted with the board's own adapter when the page parses.
Association repost boards (KVCA, KOFIA) are accepted by their collector channel
id; for the KOFIA board 17 listing, which the Seoul source worker already
serves, the bare listing is also read once through that worker when its token
is present, to tell a runner-only block from a site outage.
With --detail-url, one notice page on the same host is also read, kept the
same way, and parsed with the board's own detail adapter; the raw attachment
link tags are logged so a changed download link format can be seen.
Nothing is published and nothing is written to a database.
"""
import os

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
    from . import collect_shared_lp_notices as shared
    from .lp_regional_transport import fetch_kofia_listing
except ImportError:
    from collect_lp_institution_boards import _html, adapter, load_configs, request_headers
    import collect_shared_lp_notices as shared
    from lp_regional_transport import fetch_kofia_listing


LIMIT = 3_000_000
_TAG = re.compile(r'<(script|style)\b.*?</\1>|<[^>]+>', re.I | re.S)
_HREF = re.compile(r'href=["\']([^"\'#]{1,300})["\']', re.I)
_TITLE = re.compile(r'<title[^>]*>(.*?)</title>', re.I | re.S)
_FILE_TAG = re.compile(r'<a\b[^>]*(?:download|filedown|attach)[^>]*>', re.I)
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


def _rows(body, url, channel, config):
    if channel in shared.CHANNELS:
        return len(shared.parse_listing(shared.decode_html(body), url, channel)[0])
    return len(adapter(config).parse_listing(_html(body), url, config))


def regional(out, url, token, fetch_regional=fetch_kofia_listing):
    """One read of the bare KOFIA board 17 listing through the Seoul worker."""
    entry = {'url': url, 'via': 'seoul_worker'}
    try:
        raw = fetch_regional(url, None, token)
    except (ValueError, OSError) as error:
        entry['transport_error'] = str(error)[:200]
        return entry
    body = raw[:LIMIT]
    (out / 'regional.bin').write_bytes(body)
    entry.update({'file': 'regional.bin', 'http_status': 200, 'bytes': len(body),
                  'sha256': hashlib.sha256(body).hexdigest(), **describe(body)})
    try:
        entry['rows'] = _rows(body, url, 'kofia_17', None)
    except (ValueError, UnicodeError) as error:
        entry['parse_error'] = str(error)[:200]
    return entry


def detail(out, url, config, acquire=fetch, max_redirects=3):
    """Read one notice page on the channel's own host and try its detail adapter."""
    host = urlsplit(config['listing_url']).hostname
    start = urlsplit(url)
    if start.scheme != 'https' or start.hostname != host or start.username or start.password:
        raise ValueError('detail URL must be an https page on the channel host')
    entry, hops = {'url': url}, []
    entry['hops'] = hops
    for _ in range(max_redirects + 1):
        try:
            status, final_url, headers, raw = acquire(url, config['listing_url'])
        except OSError as error:
            entry['transport_error'] = type(error).__name__
            entry['transport_detail'] = str(error)[:200]
            return entry
        body = raw[:LIMIT]
        name = f'detail-{len(hops)}.bin'
        (out / name).write_bytes(body)
        text = _decode(body)
        hops.append({'url': url, 'file': name, 'http_status': status, 'final_url': final_url,
                     'response_headers': headers, 'bytes': len(body),
                     'sha256': hashlib.sha256(body).hexdigest(), 'truncated': len(raw) > LIMIT,
                     'file_tags': [tag[:400] for tag in _FILE_TAG.findall(text)[:20]],
                     **describe(body, ('download', 'file', 'attach'))})
        location = headers.get('Location')
        if status in (301, 302, 303, 307, 308) and location:
            nxt = urlsplit(urljoin(url, location))
            if nxt.scheme != 'https' or nxt.hostname != host:
                entry['stopped'] = 'redirect to another host or scheme'
                return entry
            url = urlunsplit(nxt)
            continue
        break
    entry['http_status'] = hops[-1]['http_status']
    if entry['http_status'] == 200 and not hops[-1]['truncated']:
        try:
            parsed = adapter(config).parse_detail(_html(body), url, config)
            entry['parsed'] = {'title': parsed.get('title'), 'date': parsed.get('date'),
                               'attachments': parsed.get('attachments', [])}
        except (ValueError, UnicodeError) as error:
            entry['parse_error'] = str(error)[:200]
    return entry


def check(out, channel, acquire=fetch, pause=1.0, max_redirects=3, token=None, fetch_regional=fetch_kofia_listing,
          detail_url=None):
    configs = load_configs(include_pending=True)
    if channel in shared.CHANNELS:
        config = {'listing_url': shared.CHANNELS[channel]}
    elif channel in configs:
        config = configs[channel]
    else:
        raise ValueError('unknown institution board channel')
    association = channel in shared.CHANNELS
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
                entry['transport_detail'] = str(error)[:200]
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
            if (status == 200 and not hops[-1]['truncated'] and 'list' in urlsplit(url).path
                    and (association or url != config['listing_url'])):
                try:
                    entry['rows'] = _rows(body, url, channel, config)
                except (ValueError, UnicodeError) as error:
                    entry['parse_error'] = str(error)[:200]
            break
        entry['http_status'] = hops[-1]['http_status'] if hops else None
        if pause:
            time.sleep(pause)
    report['all_ok'] = all(e.get('http_status') == 200 and 'parse_error' not in e for e in report['requests'][1:])
    if detail_url:
        if association:
            raise ValueError('detail reads are for institution board channels')
        report['detail'] = detail(out, detail_url, config, acquire, max_redirects)
    if channel == 'kofia_17' and token:
        report['regional'] = regional(out, config['listing_url'], token, fetch_regional)
    (out / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--channel', required=True)
    parser.add_argument('--detail-url')
    args = parser.parse_args()
    report = check(args.out, args.channel, token=os.environ.get('LP_SOURCE_WORKER_TOKEN') or None,
                   detail_url=args.detail_url or None)
    for entry in report['requests']:
        print(json.dumps({key: entry.get(key) for key in ('url', 'http_status', 'rows', 'parse_error',
                                                          'transport_error', 'transport_detail', 'stopped')}
                         | {'hops': [{k: hop[k] for k in ('url', 'http_status', 'bytes', 'response_headers',
                                                         'title', 'excerpt', 'links')}
                                     for hop in entry['hops']]}, ensure_ascii=False))
    if 'regional' in report:
        print(json.dumps({key: value for key, value in report['regional'].items() if key != 'links'}, ensure_ascii=False))
    if 'detail' in report:
        entry = report['detail']
        print(json.dumps({key: entry.get(key) for key in ('url', 'http_status', 'parsed', 'parse_error',
                                                          'transport_error', 'transport_detail', 'stopped')}
                         | {'hops': [{k: hop[k] for k in ('url', 'http_status', 'bytes', 'title', 'file_tags', 'links')}
                                     for hop in entry['hops']]}, ensure_ascii=False))
    print(json.dumps({'channel': report['channel'], 'all_ok': report['all_ok']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
