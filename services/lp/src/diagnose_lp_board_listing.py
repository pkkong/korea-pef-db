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
With --listing-url (repeatable, up to five), another board listing on the same
host (for example the KBIZ press-release board, mnSeq=207, searched by title)
is read and kept the same way; its rows are parsed with the channel's own
listing adapter, and when that fails the view controls and a tag-free text of
the page are logged instead, so a result announcement can be located by date
and title before any collection path is added.
For the KDB press-release board (channel kdb_press), the extra listings are
the board's own JSON title-search requests (/BOUBUF01R01.jct, press board
SMR024 only, checked by the bank adapter), so a pre-2024 joint fund result that
the notice board no longer keeps can be located by date and title.
For the K-FINCO JSON notice API (channel kfinco), the board's retained span is
also read: the oldest page of the bare listing and up to three pages of a few
PE-related keyword searches, each row logged with its date, title and closed
flag, so a year without a recruitment title can be told from a board that no
longer keeps that year.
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
    from . import lp_board_adapters_banks as banks
    from .lp_regional_transport import fetch_kofia_listing
except ImportError:
    from collect_lp_institution_boards import _html, adapter, load_configs, request_headers
    import collect_shared_lp_notices as shared
    import lp_board_adapters_banks as banks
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
    # A stray byte (e.g. 0xA0 in an EUC-KR page) must not turn the whole page into mojibake.
    return min((raw.decode(name, 'replace') for name in ('utf-8', 'cp949')), key=lambda t: t.count('\ufffd'))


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
                     'ends_html': '</html>' in text[-2000:].lower(),
                     'text_tail': ' '.join(html_lib.unescape(_TAG.sub(' ', text)).split())[-2500:],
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


_VIEW_CALL = re.compile(r'goView\((\d+)')
_ROW = re.compile(r'<tr\b.*?</tr>', re.I | re.S)
MAX_EXTRA_LISTINGS = 5


def extra_listing(out, index, url, config, acquire=fetch):
    """Read one more listing page on the channel host (no redirects followed) and log its rows."""
    host = urlsplit(config['listing_url']).hostname
    start = urlsplit(url)
    kdb_press = config.get('listing_url') == banks.KDB_PRESS_BOARD
    if (start.scheme != 'https' or start.hostname != host or start.username or start.password
            or ('list' not in start.path and not (kdb_press and start.path == '/BOUBUF01R01.jct'))):
        raise ValueError('listing URL must be an https listing page on the channel host')
    if kdb_press:
        banks._context(url, config)  # the bank adapter rejects any other board, menu or payload
    entry = {'url': url}
    try:
        status, final_url, headers, raw = acquire(url, config['listing_url'])
    except OSError as error:
        entry['transport_error'] = type(error).__name__
        entry['transport_detail'] = str(error)[:200]
        return entry
    body = raw[:LIMIT]
    name = f'listing-{index}.bin'
    (out / name).write_bytes(body)
    text = _decode(body)
    entry.update({'file': name, 'http_status': status, 'final_url': final_url, 'response_headers': headers,
                  'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(), 'truncated': len(raw) > LIMIT})
    if status != 200 or entry['truncated']:
        return entry
    try:
        page = body.decode('utf-8') if kdb_press else _html(body)  # the KDB search answers JSON
        rows = adapter(config).parse_listing(page, url, config)
        entry['rows'] = [{'date': r.get('date'), 'source_id': r.get('source_id'), 'title': r.get('title')}
                         for r in rows][:50]
    except (ValueError, UnicodeError) as error:
        entry['parse_error'] = str(error)[:200]
        entry['view_ids'] = list(dict.fromkeys(_VIEW_CALL.findall(text)))[:50]
        # Each table row that opens a post, as tag-free text (number, title, date), so rows are readable in a log.
        rows = [row for row in _ROW.findall(text) if _VIEW_CALL.search(row)]
        if not rows:  # Boards laid out without table rows: the markup that follows each post control.
            rows = [text[m.start():m.start() + 1500].split('goView(', 2)[1] for m in _VIEW_CALL.finditer(text)]
        entry['row_texts'] = [' '.join(html_lib.unescape(_TAG.sub(' ', '<' + row)).split())[:300]
                              for row in rows][:50]
        if not entry['row_texts']:
            entry['text'] = ' '.join(html_lib.unescape(_TAG.sub(' ', text)).split())[:6000]
    return entry


KFINCO_SPAN_WORDS = ('사모', 'PEF', '블라인드', '출자', '운용사')
KFINCO_SPAN_PAGES = 3


def _kfinco_list_url(listing_url, page, word):
    parsed = urlsplit(listing_url)
    return urlunsplit(parsed._replace(query=urlencode({'page': str(page), 'size': '10', 'searchKeyword': word})))


def native_fetch(url, referer=None):
    """Like fetch, but verifies with the OS trust store (the K-FINCO chain needs it, as in the daily job)."""
    import ssl
    import truststore
    from urllib.request import HTTPSHandler
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise ValueError('native TLS must verify certificate and hostname')
    try:
        response = build_opener(_NoRedirect(), HTTPSHandler(context=context)).open(
            Request(url, headers=request_headers(referer)), timeout=20)
    except HTTPError as error:
        response = error
    with response:
        kept = {key: response.headers[key][:300] for key in _SAFE_HEADERS if key in response.headers}
        return response.status, response.geturl(), kept, response.read(LIMIT + 1)


def kfinco_span(out, config, acquire=None, pause=1.0):
    """Oldest bare-listing page and the first pages of a few keyword searches (read-only)."""
    reads = []
    acquire = acquire or native_fetch

    def read(page, word):
        url = _kfinco_list_url(config['listing_url'], page, word)
        entry = {'url': url, 'search': word, 'page': page}
        reads.append(entry)
        try:
            status, _, headers, raw = acquire(url, config['listing_url'])
        except OSError as error:
            entry['transport_error'] = type(error).__name__
            return None
        body = raw[:LIMIT]
        name = f'kfinco-span-{len(reads):02d}.bin'
        (out / name).write_bytes(body)
        entry.update({'file': name, 'http_status': status, 'bytes': len(body),
                      'sha256': hashlib.sha256(body).hexdigest()})
        if status != 200 or len(raw) > LIMIT:
            return None
        try:
            value = json.loads(body.decode('utf-8'))
            rows, total = value['list'], value['totalCount']
            if value.get('success') is not True or not isinstance(rows, list) or type(total) is not int:
                raise ValueError('unexpected KFINCO listing schema')
            entry['total'] = total
            entry['rows'] = [{'date': r.get('ntDate'), 'closed': r.get('closed'),
                              'title': ' '.join(str(r.get('ntTitle') or '').split())[:160]}
                             for r in rows if isinstance(r, dict)]
        except (ValueError, KeyError, TypeError, UnicodeError) as error:
            entry['parse_error'] = str(error)[:200]
            return None
        if pause:
            time.sleep(pause)
        return total

    total = read(1, '')
    if total:
        last = max(1, (total + 9) // 10)
        if last > 1:
            read(last, '')
    for word in KFINCO_SPAN_WORDS:
        found = read(1, word)
        for page in range(2, min(KFINCO_SPAN_PAGES, max(1, ((found or 0) + 9) // 10)) + 1):
            read(page, word)
    dates = [r['date'] for e in reads if e['search'] == '' for r in e.get('rows', []) if r.get('date')]
    return {'reads': reads, 'bare_total': total, 'oldest_bare_date': min(dates) if dates else None}


def check(out, channel, acquire=fetch, pause=1.0, max_redirects=3, token=None, fetch_regional=fetch_kofia_listing,
          detail_url=None, listing_urls=()):
    configs = load_configs(include_pending=True)
    if channel in shared.CHANNELS:
        config = {'listing_url': shared.CHANNELS[channel]}
    elif channel == 'kdb_press':
        config = {**configs['kdb'], 'listing_url': banks.KDB_PRESS_BOARD}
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
    if listing_urls:
        if association:
            raise ValueError('extra listing reads are for institution board channels')
        if len(listing_urls) > MAX_EXTRA_LISTINGS:
            raise ValueError('too many extra listing pages')
        report['extra_listings'] = []
        for index, url in enumerate(listing_urls):
            report['extra_listings'].append(extra_listing(out, index, url, config, acquire))
            if pause:
                time.sleep(pause)
    if channel == 'kfinco':
        report['kfinco_span'] = kfinco_span(out, config, None if acquire is fetch else acquire, pause)
    if channel == 'kofia_17' and token:
        report['regional'] = regional(out, config['listing_url'], token, fetch_regional)
    (out / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--channel', required=True)
    parser.add_argument('--detail-url')
    parser.add_argument('--listing-url', action='append', default=[])
    args = parser.parse_args()
    report = check(args.out, args.channel, token=os.environ.get('LP_SOURCE_WORKER_TOKEN') or None,
                   detail_url=args.detail_url or None, listing_urls=tuple(args.listing_url))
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
                         | {'hops': [{k: hop[k] for k in ('url', 'http_status', 'bytes', 'title', 'file_tags', 'links',
                                                         'ends_html', 'text_tail')}
                                     for hop in entry['hops']]}, ensure_ascii=False))
    for entry in report.get('extra_listings', []):
        print(json.dumps({key: entry[key] for key in ('url', 'http_status', 'bytes', 'final_url', 'rows',
                                                      'parse_error', 'view_ids', 'row_texts', 'text', 'transport_error',
                                                      'transport_detail') if key in entry}, ensure_ascii=False))
    if 'kfinco_span' in report:
        span = report['kfinco_span']
        print(json.dumps({'kfinco_bare_total': span['bare_total'], 'oldest_bare_date': span['oldest_bare_date']},
                         ensure_ascii=False))
        for entry in span['reads']:
            print(json.dumps(entry, ensure_ascii=False))
    print(json.dumps({'channel': report['channel'], 'all_ok': report['all_ok']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
