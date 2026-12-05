"""Collect official PE notices since a fixed start date from institution boards.

User decision 2026-11-14: every PE notice since 2020-01-01 must be archived so that
institution-level changes (size, leagues, selected GPs, strategy) can be shown.

The listing walk reuses the inventory audit (same parsers and boundaries); each
notice reuses the daily collector's `fetch_notice` and is validated with
`validate_notice(..., history_listing=True)`. Output is a review bundle: no DB
write, no program projection, no publication. Attachment bytes are written to a
separate directory so the text bundle stays small enough for a review branch.
"""
import argparse
import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import audit_lp_official_inventory as inventory
    from . import collect_lp_institution_boards as boards
    from .collect_shared_lp_notices import classify_scope
except ImportError:
    import audit_lp_official_inventory as inventory
    import collect_lp_institution_boards as boards
    from collect_shared_lp_notices import classify_scope


def _kgrowth_tools():
    """성장금융 detail parser and the proven one-body-one-file public session."""
    try:
        from . import diagnose_kgrowth_history_session as control
        from .collect_lp_history_attachments import read_attachment
        from .collect_lp_history_bodies import read_body
        from .kgrowth_listing import LIST_URL
        from .lp_history_sources import canonical_url
    except ImportError:
        import diagnose_kgrowth_history_session as control
        from collect_lp_history_attachments import read_attachment
        from collect_lp_history_bodies import read_body
        from kgrowth_listing import LIST_URL
        from lp_history_sources import canonical_url
    return control, read_attachment, read_body, LIST_URL, canonical_url

KIND = 'lp_institution_history_v1'
KDB_PRESS = 'kdb_press'


def _compact(text):
    return re.sub(r'\s+', '', text)
# Titles kept for PE history: the same predicate the daily board collector uses,
# minus titles the inventory marks explicitly VC-only or outside policy.
_RELEVANT = re.compile(r'위탁|운용사|블라인드|PEF?|사모|선정', re.I)
_FUND = re.compile(r'(?:출자|펀드).*(?:공고|모집|공모|요청|결과)')


def history_candidate(row, institution):
    title = row['title']
    if row.get('title_scope') in ('outside_policy', 'vc_explicit') or not row.get('relevant'):
        return False
    return bool((_RELEVANT.search(title) or institution in {'kdb', 'ibk'} and re.search(r'출자사업|펀드', title)
                 or _FUND.search(title)) and classify_scope(title, title) != 'outside')


def _listing_row(receipt, notice_url, config):
    """The board adapter's own row for this notice. Search words and page numbers in
    notice URLs differ between queries (SEMA), so rows match on the official notice key."""
    institution = config['institution_id']
    rows = boards.adapter(config).parse_listing(receipt['html'], receipt['url'], config)
    exact = next((row for row in rows if row['url'] == notice_url), None)
    if exact:
        return exact
    key = inventory.notice_key(institution, notice_url)
    matches = [row for row in rows if inventory.notice_key(institution, row['url']) == key]
    return matches[0] if len(matches) == 1 else None


def kgrowth_attachment_text(raw):
    """Use the same reader when collecting and replaying a retained attachment."""
    if raw[:5] == b'%PDF-':
        return _kgrowth_tools()[1](raw)['text']
    if raw[:4] == b'\xd0\xcf\x11\xe0':
        return boards.attachment_text(raw, 'attachment.hwp')
    if raw[:2] == b'PK':
        return boards.attachment_text(raw, 'attachment.hwpx')
    raise ValueError('unrecognised attachment format')


def _kgrowth_notice(row, listing_receipt, body_fetch, session_factory, checked_at, holds):
    control, read_attachment, read_body, list_url, canonical_url = _kgrowth_tools()
    ident = row['source_id'] if re.fullmatch(r'[1-9]\d*', str(row['source_id'])) else \
        re.search(r'idx=(\d+)', row['url'])[1]
    url = canonical_url(ident, 'kgrowth')
    raw = body_fetch(url, list_url)
    detail = read_body(ident, raw, 'kgrowth')
    if detail['date'] != row['date']:
        raise ValueError('official listing/detail date differs')
    n = {**detail, 'institution_id': 'kgrowth', 'checked_at': checked_at, 'source_channel': 'institution_board',
         'discovery_provenance': {'kind': 'kgrowth_history_2020_v1', 'listing': listing_receipt,
                                  'detail_sha256': hashlib.sha256(raw).hexdigest(),
                                  'detail_response_base64': base64.b64encode(raw).decode('ascii')},
         'attachment_hashes': {}, 'attachment_texts': {}, 'attachment_bytes': {}}
    outside = classify_scope(n['title'], n['title']) in {'outside', 'vc_only'}
    # 성장금융 detail pages list bare download URLs (no file names): the reader is picked
    # from the file's own signature, and at most four files are fetched per notice.
    for file_url in ([] if outside else n.get('attachments', [])[:4]):
        try:
            session = session_factory({'source_id': ident, 'source_url': url, 'attachment_url': file_url})
            session(url, 'body')
            file = session(file_url, 'file')
            file = file['raw'] if isinstance(file, dict) else file
            if control._blocked(file[:4096].decode('cp949', errors='ignore')):
                raise ValueError('public file blocked')
            text = kgrowth_attachment_text(file)
            n['attachment_bytes'][file_url] = base64.b64encode(file).decode('ascii')
            n['attachment_hashes'][file_url] = hashlib.sha256(file).hexdigest()
            if text:
                n['attachment_texts'][file_url] = text
        except Exception as exc:
            holds.append({'stage': 'history_attachment', 'url': file_url, 'notice_url': url, 'error': str(exc)[:300]})
    return n


def row_index(rows, institution):
    """Every listing row in the window (title, date, URL, title scope) so a reviewer can tell
    a notice that was never on the board from one the title filter set aside."""
    return [{'date': r['date'], 'title': r['title'], 'url': r['url'], 'title_scope': r.get('title_scope'),
             'relevant': bool(r.get('relevant')), 'candidate': history_candidate(r, institution)}
            for r in sorted(rows, key=lambda r: (r['date'], r['url']), reverse=True)]


def _kexim_tools():
    try:
        from . import collect_kexim_programs as kexim
    except ImportError:
        import collect_kexim_programs as kexim
    return kexim


def kexim_notice(row, receipt, fetch, checked_at):
    """One KEXIM fund notice: the daily collector's detail parser, retained detail bytes and
    the first attachment's retained bytes (same proof kinds as the daily path, no review)."""
    kexim = _kexim_tools()
    match = re.search(r'/HPHKBI039M01/(\d+)', row['url'])
    if not match:
        raise ValueError('KEXIM listing row has no notice number')
    source_id = match[1]
    raw = fetch(f'{kexim.BOARD}/{source_id}')
    notice = kexim.parse_detail(source_id, raw)
    if notice['date'] != row['date']:
        raise ValueError('official listing/detail date differs')
    kexim.retain_detail_proof(notice, raw)
    notice.update({'institution_id': 'kexim', 'checked_at': checked_at, 'source_channel': 'institution_board',
                   'discovery_provenance': {'kind': 'kexim_history_listing_v1',
                                            'listing': {'url': receipt['url'], 'sha256': receipt['sha256'], 'html': None}},
                   'attachment_hashes': {}, 'attachment_texts': {}, 'attachment_bytes': {}})
    if notice['attachments']:
        url = notice['attachments'][0]['url']
        kexim._attachment_identity(notice, url)
        file = fetch(url)
        if not isinstance(file, bytes) or len(file) > kexim.MAX_FILE_BYTES:
            raise ValueError('KEXIM attachment exceeds raw evidence size limit')
        notice['attachment_hashes'][url] = hashlib.sha256(file).hexdigest()
        notice['attachment_bytes'][url] = base64.b64encode(file).decode('ascii')
        proof = kexim.retain_attachment_proof(notice, file)
        proof.pop('raw_base64', None)  # bytes travel once, in the attachment artifact
        if file.startswith(b'%PDF'):
            try:
                notice['attachment_texts'][url] = kexim._pdf_text(file)
            except Exception as error:
                notice.setdefault('attachment_read_error', type(error).__name__)
    return notice


def koreapost_notice(row, receipt, fetch, checked_at):
    """One Korea Post PE notice: the daily collector's detail parser and up to four
    attachments (bytes to the artifact, text when the shared reader can read them)."""
    try:
        from . import collect_koreapost_program as koreapost
        from .lp_attachment_text import extract_attachment
    except ImportError:
        import collect_koreapost_program as koreapost
        from lp_attachment_text import extract_attachment
    match = re.search(r'[?&]list_no=(\d+)', row['url'])
    if not match:
        raise ValueError('Korea Post listing row has no notice number')
    number = match[1]
    raw = fetch(f'{koreapost.BASE}/board.es?mid=a10510000000&bid=0041&act=view&list_no={number}')
    notice = koreapost._detail(number, raw)
    if notice['date'] != row['date']:
        raise ValueError('official listing/detail date differs')
    notice.update({'institution_id': 'koreapost', 'checked_at': checked_at, 'source_channel': 'institution_board',
                   'discovery_provenance': {'kind': 'koreapost_history_listing_v1',
                                            'listing': {'url': receipt['url'], 'sha256': receipt['sha256'], 'html': None},
                                            'detail_sha256': hashlib.sha256(raw).hexdigest(),
                                            'detail_response_base64': base64.b64encode(raw).decode('ascii')},
                   'attachment_hashes': {}, 'attachment_texts': {}, 'attachment_bytes': {}, 'attachment_read_errors': {}})
    for url in notice['attachments'][:4]:
        file = fetch(url)
        if not file.startswith((b'%PDF', b'PK', bytes.fromhex('d0cf11e0'))):
            raise ValueError('Official Korea Post attachment is invalid')
        notice['attachment_hashes'][url] = hashlib.sha256(file).hexdigest()
        notice['attachment_bytes'][url] = base64.b64encode(file).decode('ascii')
        try:
            notice['attachment_texts'][url] = extract_attachment(file)['text']
        except Exception as error:  # an unreadable file (e.g. a spreadsheet form) stays retained as bytes
            notice['attachment_read_errors'][url] = type(error).__name__
    return notice


def ktcu_notice(row, receipt, fetch, checked_at):
    """One 교직원공제회 PE notice: the daily collector's detail parser and up to four
    attachments, fetched right after the detail page (download tokens rotate per page load)."""
    try:
        from . import collect_ktcu_program as ktcu
        from .lp_attachment_text import extract_attachment
    except ImportError:
        import collect_ktcu_program as ktcu
        from lp_attachment_text import extract_attachment
    match = re.fullmatch(r'https://www\.ktcu\.or\.kr/PPW-CSB-000101/(\d+)', row['url'])
    if not match:
        raise ValueError('KTCU listing row has no notice number')
    raw = fetch(f'{ktcu.BASE}/PPW-CSB-000101/{match[1]}')
    notice = ktcu.parse_notice(match[1], raw)
    if notice['date'] != row['date']:
        raise ValueError('official listing/detail date differs')
    notice.update({'institution_id': 'ktcu', 'checked_at': checked_at, 'source_channel': 'institution_board',
                   'discovery_provenance': {'kind': 'ktcu_history_listing_v1',
                                            'listing': {'url': receipt['url'], 'sha256': receipt['sha256'], 'html': None},
                                            'detail_sha256': hashlib.sha256(raw).hexdigest(),
                                            'detail_response_base64': base64.b64encode(raw).decode('ascii')},
                   'attachment_hashes': {}, 'attachment_texts': {}, 'attachment_bytes': {}, 'attachment_read_errors': {}})
    for item in notice['attachments'][:4]:
        url = item['url']
        if not url.startswith(ktcu.BASE + '/comm/getFile?'):
            raise ValueError('KTCU attachment outside the official download path')
        file = fetch(url)
        if not isinstance(file, bytes) or not file.startswith((b'%PDF', b'PK', bytes.fromhex('d0cf11e0'))):
            notice['attachment_read_errors'][url] = 'not a document'
            continue
        notice['attachment_hashes'][url] = hashlib.sha256(file).hexdigest()
        notice['attachment_bytes'][url] = base64.b64encode(file).decode('ascii')
        try:
            notice['attachment_texts'][url] = extract_attachment(file)['text']
        except Exception as error:  # kept as bytes for a later reader
            notice['attachment_read_errors'][url] = type(error).__name__
    return notice


def koreapost_credit_title(title):
    """우본 domestic acquisition-finance or PEF credit-strategy calls (12/4 user decision: PE credit
    leagues are published as 크레딧). History review only: their titles lack `PEF`, or are classed
    outside policy by the credit keyword, so the PE title filter never read their originals.
    Domestic infrastructure/real-estate loan funds stay out."""
    compact = re.sub(r'\s+', '', title).casefold()
    if not ('우체국' in compact or '우정사업본부' in compact) or '국내' not in compact:
        return False
    if any(term in compact for term in ('인프라', '부동산')):
        return False
    return '인수금융' in compact or ('pef' in compact and '크레딧' in compact)


def collect_listing_only(institution, start, end, *, max_pages=150, page_budget=1500, checked_at=None, fetch_factory=None,
                         max_notices=400):
    """Board-listing institutions with a dedicated (non-history) collector: listing rows only.

    No detail page, attachment, DB write or publication. The bundle shows which official
    notices exist in the window so the next step can target them. KEXIM candidate rows
    additionally get their detail page and first attachment (the daily collector only
    reaches its rolling year), still without review, DB write or publication."""
    if institution not in inventory.CORE or institution == 'kgrowth':
        raise ValueError(f'{institution}: no listing-only history path')
    checked_at = checked_at or datetime.now(timezone.utc).isoformat()
    try:
        from .collect_koreapost_program import _get as koreapost_get, _pe_discovery_title
    except ImportError:
        from collect_koreapost_program import _get as koreapost_get, _pe_discovery_title
    # Detail readers for listing institutions whose daily collector stops at its rolling year.
    try:
        from .collect_ktcu_program import _pe_candidate_title as ktcu_title, _get as ktcu_get
    except ImportError:
        from collect_ktcu_program import _pe_candidate_title as ktcu_title, _get as ktcu_get
    DETAIL_READERS = {'kexim': (kexim_notice, lambda title: True),
                      'koreapost': (koreapost_notice, _pe_discovery_title),
                      'ktcu': (ktcu_notice, ktcu_title)}
    listing_fetch_factory = fetch_factory
    if fetch_factory is None and institution == 'koreapost':
        # The default session is refused at the TLS handshake (observed 2026-12-03); the daily
        # collector's fetch keeps certificate verification and adds the older server ciphers.
        listing_fetch_factory = lambda *a: koreapost_get
    # 교직원공제회: the whole board refused requests past page 31 (2026-12-03, back to 2021-04);
    # its own title searches (PEF, 블라인드) reach 2020 in a few pages.
    listing = inventory.audit({'programs': []}, as_of=end, max_pages=max_pages, page_budget=page_budget,
                              configs={}, scope={'confirmed_institution_ids': [institution], 'priority_verification_ids': []},
                              fetch_factory=listing_fetch_factory, independent=institution != 'ktcu', start=start)
    entry = listing['institutions'][0]
    rows = [r for r in entry['rows'] if r['date'] <= end]
    bundle = {'kind': KIND, 'institution_id': institution, 'window': listing['window'], 'checked_at': checked_at,
              'listing_only': institution not in DETAIL_READERS,
              'listing': {'status': entry['status'], 'queries': entry['queries'], 'holds': listing['holds'],
                          'rows': len(entry['rows']), 'row_index': row_index(rows, institution)},
              'listing_receipts': {}, 'notices': [], 'holds': [], 'skipped': [],
              'candidate_count': sum(history_candidate(r, institution) for r in rows),
              'coverage': {'detail_count': 0, 'attachment_count': 0}}
    if institution not in DETAIL_READERS:
        return bundle
    read, wanted = DETAIL_READERS[institution]
    fetch = (fetch_factory or (lambda *a: inventory.kexim_fetcher() if institution == 'kexim'
                               else ktcu_get if institution == 'ktcu' else koreapost_get))(None)
    candidates = sorted((r for r in rows if history_candidate(r, institution) and wanted(r['title'])
                         or institution == 'koreapost' and r.get('relevant') and koreapost_credit_title(r['title'])),
                        key=lambda r: (r['date'], r['url']), reverse=True)
    if len(candidates) > max_notices:
        bundle['holds'].append({'stage': 'history_budget', 'error': f'{len(candidates)} candidates > {max_notices}; oldest left'})
    for row in candidates[:max_notices]:
        try:
            notice = read(row, listing['receipts'][row['receipt_index']], fetch, checked_at)
        except Exception as exc:
            bundle['holds'].append({'stage': 'history_detail', 'url': row['url'], 'date': row['date'],
                                    'title': row['title'], 'error': str(exc)[:300]})
            continue
        notice['history_title_scope'] = row['title_scope']
        bundle['notices'].append(notice)
        bundle['coverage']['detail_count'] += 1
        bundle['coverage']['attachment_count'] += len(notice['attachment_hashes'])
    return bundle


def collect_kgrowth(start, end, *, max_pages=150, page_budget=1500, max_notices=400, body_fetch=None,
                    session_factory=None, checked_at=None):
    """성장금융 board since `start` (its 2023+ originals already come from the existing history path)."""
    control = _kgrowth_tools()[0]
    checked_at = checked_at or datetime.now(timezone.utc).isoformat()
    config = {'institution_id': 'kgrowth', 'listing_url': inventory.CORE['kgrowth']}
    if body_fetch is None:
        session = boards.Session(config)
        body_fetch = lambda url, referer: session(url, referer)
    session_factory = session_factory or control.PublicSession
    listing = inventory.audit({'programs': []}, as_of=end, max_pages=max_pages, page_budget=page_budget,
                              configs={}, scope={'confirmed_institution_ids': ['kgrowth'], 'priority_verification_ids': []},
                              fetch_factory=(lambda *a: (lambda url: body_fetch(url, config['listing_url']))),
                              independent=True, start=start, keep_html=True)
    entry, receipts = listing['institutions'][0], listing['receipts']
    bundle = {'kind': KIND, 'institution_id': 'kgrowth', 'window': listing['window'], 'checked_at': checked_at,
              'listing': {'status': entry['status'], 'queries': entry['queries'], 'holds': listing['holds'],
                          'rows': len(entry['rows']), 'row_index': row_index(entry['rows'], 'kgrowth')},
              'listing_receipts': {}, 'notices': [], 'holds': [], 'skipped': []}
    candidates = [r for r in entry['rows'] if r['date'] <= end and history_candidate(r, 'kgrowth')]
    bundle['candidate_count'] = len(candidates)
    attachments = 0
    for row in sorted(candidates, key=lambda r: (r['date'], r['url']), reverse=True)[:max_notices]:
        receipt = receipts[row['receipt_index']]
        listing_receipt = {'url': receipt['url'], 'html': receipt['html'], 'sha256': receipt['sha256']}
        try:
            n = _kgrowth_notice(row, listing_receipt, body_fetch, session_factory, checked_at, bundle['holds'])
        except Exception as exc:
            bundle['holds'].append({'stage': 'history_detail', 'url': row['url'], 'date': row['date'],
                                    'title': row['title'], 'error': str(exc)[:300]})
            continue
        attachments += len(n['attachment_hashes'])
        n['history_title_scope'] = row['title_scope']
        bundle['notices'].append(n)
    bundle['coverage'] = {'detail_count': len(bundle['notices']), 'attachment_count': attachments}
    return bundle


def collect(institution, start, end, *, max_pages=150, page_budget=1500, max_notices=400,
            fetch_factory=None, checked_at=None, skip_urls=(), title_contains=None):
    if institution == KDB_PRESS:
        # The KDB press-release board (SMR024) keeps the pre-2024 joint fund lifecycle
        # (recruitment, application, screening, final selection) that the notice board
        # no longer keeps. Same bank adapter and checks; only titles naming the program.
        if not title_contains or len(title_contains) > 40:
            raise ValueError('the KDB press board history needs a program title fragment')
        configs = boards.load_configs(include_pending=True)
        config = {**configs['kdb'], 'listing_url': boards.banks.KDB_PRESS_BOARD}
        bundle = _collect_board('kdb', config, start, end, max_pages=max_pages, page_budget=page_budget,
                                max_notices=max_notices, fetch_factory=fetch_factory, checked_at=checked_at,
                                skip_urls=skip_urls, title_contains=title_contains)
        return {**bundle, 'channel': KDB_PRESS, 'title_contains': title_contains}
    if institution == 'kgrowth' and fetch_factory is None:
        return collect_kgrowth(start, end, max_pages=max_pages, page_budget=page_budget,
                               max_notices=max_notices, checked_at=checked_at)
    configs = boards.load_configs(include_pending=True)
    if institution not in configs and institution in inventory.CORE and fetch_factory is None:
        return collect_listing_only(institution, start, end, max_pages=max_pages, page_budget=page_budget,
                                    checked_at=checked_at, max_notices=max_notices)
    if institution not in configs:
        raise ValueError(f'{institution}: no daily board adapter; use its dedicated history path')
    return _collect_board(institution, configs[institution], start, end, max_pages=max_pages,
                          page_budget=page_budget, max_notices=max_notices, fetch_factory=fetch_factory,
                          checked_at=checked_at, skip_urls=skip_urls, title_contains=title_contains)


def _collect_board(institution, config, start, end, *, max_pages, page_budget, max_notices, fetch_factory,
                   checked_at, skip_urls, title_contains=None):
    checked_at = checked_at or datetime.now(timezone.utc).isoformat()
    session = (fetch_factory or boards.Session)(config)
    seen_pages = {}

    def fetch(url, referer=None):
        raw = session(url, referer)
        if url not in seen_pages and len(seen_pages) < 2000:
            seen_pages[url] = raw[:2_000_000]
        return raw
    listing = inventory.audit({'programs': []}, as_of=end, max_pages=max_pages, page_budget=page_budget,
                              configs={institution: config},
                              scope={'confirmed_institution_ids': [institution], 'priority_verification_ids': []},
                              fetch_factory=lambda *a: fetch, independent=True, start=start, keep_html=True)
    entry = listing['institutions'][0]
    receipts = listing['receipts']
    bundle = {'kind': KIND, 'institution_id': institution, 'window': listing['window'], 'checked_at': checked_at,
              'listing': {'status': entry['status'], 'queries': entry['queries'], 'holds': listing['holds'],
                          'rows': len(entry['rows']), 'row_index': row_index(entry['rows'], institution)},
              'listing_receipts': {}, 'notices': [], 'holds': [], 'skipped': []}
    coverage = {'detail_count': 0, 'attachment_count': 0}
    resolver_cache = {}
    candidates = [r for r in entry['rows'] if history_candidate(r, institution) and r['url'] not in set(skip_urls)
                  and (not title_contains or _compact(title_contains) in _compact(r['title']))]
    bundle['candidate_count'] = len(candidates)
    if len(candidates) > max_notices:
        bundle['holds'].append({'stage': 'history_budget', 'error': f'{len(candidates)} candidates > {max_notices}; oldest left'})
    for row in sorted(candidates, key=lambda r: (r['date'], r['url']), reverse=True)[:max_notices]:
        receipt = receipts[row['receipt_index']]
        listing_receipt = {'url': receipt['url'], 'html': receipt['html'], 'sha256': receipt['sha256']}
        board_row = None
        try:
            board_row = _listing_row(listing_receipt, row['url'], config)
            if board_row is None:
                raise ValueError('row not found when re-reading its listing page with the board adapter')
            notice = boards.fetch_notice(board_row, listing_receipt, config, fetch, checked_at, resolver_cache,
                                         bundle['holds'], coverage)
            notice = boards.validate_notice(notice, checked_at, config, history_listing=True)
        except boards.kfinco.RestrictedNotice as exc:
            bundle['skipped'].append({'url': exc.url, 'reason': 'owner_closed'})
            continue
        except Exception as exc:
            hold = {'stage': 'history_detail', 'url': row['url'], 'date': row['date'],
                    'title': row['title'], 'error': str(exc)[:300]}
            page = seen_pages.get(board_row['url'] if board_row else row['url'])
            if page is not None:
                # Kept so the parser can be fixed against the real (older) page format.
                hold['detail_page'] = boards.decode_html(page)[:1_000_000]
            bundle['holds'].append(hold)
            continue
        notice['history_title_scope'] = row['title_scope']
        bundle['notices'].append(notice)
    bundle['coverage'] = coverage
    return bundle


def write_bundle(bundle, out):
    """Text bundle (JSON, listing receipts deduplicated) + attachment bytes as files."""
    out.mkdir(parents=True, exist_ok=True)
    files = out / 'attachments'
    files.mkdir(exist_ok=True)
    compact = {**bundle, 'notices': []}
    for notice in bundle['notices']:
        n = dict(notice)
        listing = n['discovery_provenance']['listing']
        compact['listing_receipts'][listing['sha256']] = listing
        n['discovery_provenance'] = {**n['discovery_provenance'], 'listing': {'sha256': listing['sha256'], 'url': listing['url']}}
        for url, encoded in n.pop('attachment_bytes').items():
            raw = base64.b64decode(encoded)
            (files / hashlib.sha256(raw).hexdigest()).write_bytes(raw)
        compact['notices'].append(n)
    path = out / f"{bundle['institution_id']}.json"
    path.write_text(json.dumps(compact, ensure_ascii=False) + '\n')
    return path


def summary(bundle):
    years = {}
    for n in bundle['notices']:
        years[n['date'][:4]] = years.get(n['date'][:4], 0) + 1
    return {'institution_id': bundle['institution_id'], 'listing_status': bundle['listing']['status'],
            'candidates': bundle['candidate_count'], 'collected': len(bundle['notices']),
            'attachments': bundle['coverage'].get('attachment_count', 0), 'holds': len(bundle['holds']),
            'by_year': dict(sorted(years.items())),
            'listing_rows': len(bundle['listing'].get('row_index', [])),
            'listing_only': bool(bundle.get('listing_only'))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--institutions', required=True, help='comma-separated institution ids')
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--max-pages', type=int, default=150)
    parser.add_argument('--page-budget', type=int, default=1500)
    parser.add_argument('--max-notices', type=int, default=400)
    parser.add_argument('--title-contains', help='kdb_press only: keep titles naming this program')
    args = parser.parse_args()
    rows = []
    for institution in [i.strip() for i in args.institutions.split(',') if i.strip()]:
        try:
            bundle = collect(institution, args.start, args.end, max_pages=args.max_pages,
                             page_budget=args.page_budget, max_notices=args.max_notices,
                             title_contains=args.title_contains or None)
            write_bundle(bundle, args.out)
            rows.append(summary(bundle))
        except Exception as exc:  # one institution never stops the others
            rows.append({'institution_id': institution, 'error': str(exc)[:300]})
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    (args.out / 'summary.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n')
    lines = [f'# 기관 게시판 과거 공고 수집 ({args.start} ~ {args.end})', '',
             '공식 게시판 원문(본문·첨부 텍스트)을 받아 검증만 했습니다. DB 저장·사업 연결·공개는 하지 않았습니다.', '',
             '| 기관 | 목록 상태 | 후보 | 수집 | 첨부 | 보류 | 연도별 |', '| --- | --- | ---: | ---: | ---: | ---: | --- |']
    for r in rows:
        if 'error' in r:
            lines.append(f"| {r['institution_id']} | 오류: {r['error'][:80]} | | | | | |")
        else:
            lines.append(f"| {r['institution_id']} | {r['listing_status']} | {r['candidates']} | {r['collected']} | "
                         f"{r['attachments']} | {r['holds']} | " + ', '.join(f'{y}:{n}' for y, n in r['by_year'].items()) + ' |')
    lines += ['', '기간 안 공식 목록 행 전체입니다. `후보`가 아닌 행은 제목 범위 판단(VC·범위 외 등)으로 원문을 받지 않았습니다. 목록만 읽은 기관은 상세·첨부를 받지 않았습니다.', '']
    for path in sorted(args.out.glob('*.json')):
        if path.name == 'summary.json':
            continue
        b = json.loads(path.read_text())
        lines += [f"## {b['institution_id']}{' (목록만)' if b.get('listing_only') else ''} 목록 ({len(b['listing']['row_index'])}행)", '']
        for r in b['listing']['row_index']:
            mark = '후보' if r['candidate'] else (r['title_scope'] or '-')
            title = r['title'].replace('|', ' ')
            lines.append(f"- {r['date']} · {mark} · [{title}]({r['url']})")
        lines.append('')
    (args.out / 'README.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
