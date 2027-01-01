#!/usr/bin/env python3
"""Discover issuer boards directly and retain replayable official receipts.

No association repost, fixed notice ID, prepared scope or candidate facts grant
publication. The publisher replays these parsers and attachment extraction.
"""
from __future__ import annotations
import argparse
import base64
import copy
import hashlib
import io
import json
import os
import re
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

try:
    from .lp_offering_policy import procurement_reason
    from . import lp_board_adapter_nh as nh
    from . import lp_board_shrink as shrink
    from . import lp_board_adapter_suhyup as suhyup
    from . import lp_board_adapter_cwma as cwma
    from .lp_pdf_ocr import OcrUnavailable, recognize_pdf
    from . import lp_board_adapter_nps as nps
    from .lp_attachment_policy import is_submission_form, is_submission_form_v2, is_submission_text
    from .lp_ipv4_transport import IPv4HTTPSHandler
    from .lp_kdb_dns import resolve_kdb_ipv4, resolve_geps_ipv4
    from .lp_cu_transport import CuDnsError, fetch_cu_ipv4
    from .lp_regional_transport import fetch_kfcc, fetch_cu, fetch_sema
    from .lp_transport_errors import transient_dns
    from .collect_shared_lp_notices import decode_html, classify_scope
    from .collect_lp_original_notices import OfficialRedirect, original_body_hash, safe_host
    from .lp_attachment_text import extract_attachment
    from . import lp_board_adapters_mutuals as mutuals, lp_board_adapters_pensions as pensions
    from . import lp_board_adapter_kfcc as kfcc, lp_board_adapters_banks as banks
    from . import lp_board_adapter_pck as pck
    from . import lp_board_adapter_sema as sema
    from . import lp_board_adapter_kfinco as kfinco
    from . import lp_board_adapter_kbiz as kbiz
    from . import lp_board_adapter_moel as moel
    from . import lp_board_adapter_samsungfund as samsungfund
    from . import lp_board_adapter_miraeasset as miraeasset
    from . import lp_board_adapter_mmaa as mmaa
    from . import lp_board_adapter_geps as geps
    from . import lp_board_adapter_kamco as kamco
except ImportError:
    from lp_offering_policy import procurement_reason
    import lp_board_adapter_nh as nh
    import lp_board_shrink as shrink
    import lp_board_adapter_suhyup as suhyup
    import lp_board_adapter_cwma as cwma
    from lp_pdf_ocr import OcrUnavailable, recognize_pdf
    import lp_board_adapter_nps as nps
    from lp_attachment_policy import is_submission_form, is_submission_form_v2, is_submission_text
    from lp_ipv4_transport import IPv4HTTPSHandler
    from lp_kdb_dns import resolve_kdb_ipv4, resolve_geps_ipv4
    from lp_cu_transport import CuDnsError, fetch_cu_ipv4
    from lp_regional_transport import fetch_kfcc, fetch_cu, fetch_sema
    from lp_transport_errors import transient_dns
    from collect_shared_lp_notices import decode_html, classify_scope
    from collect_lp_original_notices import OfficialRedirect, original_body_hash, safe_host
    from lp_attachment_text import extract_attachment
    import lp_board_adapters_mutuals as mutuals
    import lp_board_adapters_pensions as pensions
    import lp_board_adapter_kfcc as kfcc
    import lp_board_adapters_banks as banks
    import lp_board_adapter_pck as pck
    import lp_board_adapter_sema as sema
    import lp_board_adapter_kfinco as kfinco
    import lp_board_adapter_kbiz as kbiz
    import lp_board_adapter_moel as moel
    import lp_board_adapter_samsungfund as samsungfund
    import lp_board_adapter_miraeasset as miraeasset
    import lp_board_adapter_mmaa as mmaa
    import lp_board_adapter_geps as geps
    import lp_board_adapter_kamco as kamco

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / 'data/lp_institution_board_channels.json'
MAX_BYTES = 12 * 1024 * 1024
MAX_DETAILS = 30
FORM = re.compile(r'양식|서식|제안서|제출서류|체크리스트|\.xlsx?$', re.I)

def is_form(name):
    return bool(FORM.search(name) and not re.search(r'공고|모집|선정계획', name))


def load_configs(*, include_pending=False):
    settings = json.loads(CONFIG.read_text())
    # A channel is keyed by its institution, or by `channel_id` when the institution has a
    # second official board (an OCIO/주간운용사 board; AGENTS.md source order 2026-11-15).
    configs = {c.get('channel_id', c['institution_id']): {'history_years': settings['history_years'], **c}
               for c in settings['channels']}
    if len(configs) != len(settings['channels']):
        raise ValueError('duplicate institution board channel')
    for key, c in configs.items():
        if 'channel_id' in c and (c.get('adapter') not in CHANNEL_ADAPTERS or key == c['institution_id']
                                  or not key.startswith(c['institution_id'] + '_')):
            raise ValueError('second institution channel needs its own adapter and channel id')
        if type(c.get('enabled',True)) is not bool:
            raise ValueError('institution enabled flag must be boolean')
        if not 1 <= c.get('max_details', MAX_DETAILS) <= 60 or not 1 <= c['history_years'] <= 4:
            raise ValueError('institution discovery budget outside supported limits')
        if c.get('lookback_days') is not None and not 1 <= c['lookback_days'] <= 1461:
            raise ValueError('institution lookback period outside supported limits')
        if 'since' in c and (c.get('adapter') not in CHANNEL_ADAPTERS or 'lookback_days' in c
                             or not re.fullmatch(r'20[2-9]\d-\d{2}-\d{2}', str(c['since']))
                             or c['since'] < '2020-01-01' or c.get('pages', 0) > 10):
            raise ValueError('a fixed start date is only for small second channels (2020-01-01 or later)')
        _extraction_version(c)
    return {i:c for i,c in configs.items() if include_pending or c.get('enabled',True)}


# Boards that declined automated reading (robots rule or refusal, checked 12/31), block the hosted
# runner, or gave no answer to that check (ibk: visits from a new place are undecided). A stand-in
# job is a new kind of runner for them, so it never calls them.
STAND_IN_SKIPS = frozenset({'sema', 'tp', 'mmaa', 'geps', 'kamco', 'kfinco', 'kfcc', 'cwma', 'moel_iaci_ocio',
                            'ibk'})


def collect_as_stand_in(configs, collector=None):
    """Read the other boards; each skipped one is listed as unread and keeps its stored notices."""
    skipped = {key: c for key, c in configs.items() if key in STAND_IN_SKIPS}
    result = (collector or collect)({key: c for key, c in configs.items() if key not in skipped})
    for config in skipped.values():
        result['holds'].append({
            'institution_id': config['institution_id'], 'stage': 'institution_listing',
            **({'channel_id': config['channel_id']} if 'channel_id' in config else {}),
            'error': '못 읽음: 대신 실행에서는 이 게시판을 읽지 않음; 직전 자료 유지'})
    return result


CHANNEL_ADAPTERS = {'samsungfund_ocio', 'miraeasset_ocio'}


def bounded(config):
    """The listing walk stops at an observed date boundary (lookback window or fixed start)."""
    return bool(config.get('lookback_days') or config.get('since'))


def channel_key(record):
    """Config key of a channel, or of the channel a notice came from."""
    return record.get('channel_id', record['institution_id'])


def adapter(config):
    if config.get('adapter') == 'samsungfund_ocio':
        return samsungfund
    if config.get('adapter') == 'miraeasset_ocio':
        return miraeasset
    institution = config['institution_id']
    if institution == 'nh_central':
        return nh
    if institution == 'suhyup':
        return suhyup
    if institution == 'cwma':
        return cwma
    if institution == 'nps':
        return nps
    if institution in {'kdb', 'ibk'}:
        return banks
    if institution == 'kfcc':
        return kfcc
    if institution == 'pck_pension':
        return pck
    if institution == 'sema':
        return sema
    if institution == 'kbiz':
        return kbiz
    if institution == 'mmaa':
        return mmaa
    if institution == 'geps':
        return geps
    if institution == 'kamco':
        return kamco
    if institution in {'moel_eif', 'moel_iaci'}:
        return moel
    if institution == 'kfinco':
        return kfinco
    if institution in {'poba', 'pmaa'}:
        return mutuals
    if institution in {'tp', 'cu'}:
        return pensions
    raise ValueError('unsupported institution board adapter')


def listing_urls(config):
    planner = getattr(adapter(config), 'listing_urls', None)
    if planner:
        yield from planner(config)
        return
    if config['institution_id'] in {'kdb', 'ibk'}:
        yield from (request['url'] for request in banks.listing_requests(config))
        return
    for base in config.get('listing_urls',[config['listing_url']]):
        parsed = urlsplit(base)
        for search in config['searches']:
            for page in range(1, config['pages'] + 1):
                params = dict(parse_qsl(parsed.query))
                params.update({config['search_param']: search, config['page_param']: str(page)})
                yield urlunsplit(parsed._replace(query=urlencode(params)))


def digest(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def listing_receipt_urls(config):
    """Keep captured TP receipts valid after the 100-to-10 row migration.

    This is validation-only: discovery still requests the current configuration.
    Preserve the exact issuer, board, title query and configured page number.
    """
    urls = set(listing_urls(config))
    if config['institution_id'] == 'tp':
        for url in list(urls):
            parsed = urlsplit(url)
            params = dict(parse_qsl(parsed.query))
            if params.get('pageItm') == '10':
                params['pageItm'] = '100'
                urls.add(urlunsplit(parsed._replace(query=urlencode(params))))
    return urls


def _same_host(url, config):
    if urlsplit(url).scheme != 'https' or safe_host(url) != safe_host(config['listing_url']):
        raise ValueError('official institution HTTPS host mismatch')


def request_headers(referer=None):
    headers = {'User-Agent': 'Mozilla/5.0 (LP official board collector)',
               'Accept-Encoding': 'identity', 'Connection': 'close'}
    if referer:
        headers['Referer'] = referer
    return headers


# 12/4 user decision (B-8a): SEMA blocks overseas (GitHub runner) access. Observed
# block shapes: a 302 to the KISTI maintenance notice (12/4), HTTP 410 and an HTTP 200
# "해외 접속 제한" notice page (12/3). Only these select one Seoul-transport request.
SEMA_BLOCK_REDIRECT = re.compile(r'https://maintenance\.kisti\.re\.kr/sema_[A-Za-z0-9_]{1,64}\.html')
SEMA_BLOCK_TEXT = '해외 접속 제한'.encode('utf-8')


class SemaRunnerBlocked(Exception):
    pass


class SemaRedirect(OfficialRedirect):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if SEMA_BLOCK_REDIRECT.fullmatch(newurl or ''):
            raise SemaRunnerBlocked(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def sema_connection_dropped(exc):
    """12/5 B-8a: SEMA closes or stalls overseas (runner) connections without any
    HTTP answer while the Seoul transport reads it. Only a closed/reset/refused
    connection or a timeout counts; HTTP, TLS and DNS errors do not."""
    if isinstance(exc, HTTPError):
        return False
    reason = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(reason, (TimeoutError, ConnectionError)) and not transient_dns(exc)


def sema_block_page(raw):
    return (isinstance(raw, bytes) and len(raw) < 512 * 1024 and SEMA_BLOCK_TEXT in raw
            and b'dataTbl' not in raw and b'writeForm' not in raw)


class Session:
    def __init__(self, config):
        self.config = config
        self.regional_fetches = 0
        self.sema_runner_dropped = False
        self.native_ipv4_fetches = 0
        self.dns_ipv4_fetches = 0
        self.alternate_dns_lookups = 0
        cookies = CookieJar()
        redirect = SemaRedirect if config['institution_id'] == 'sema' else OfficialRedirect
        self.opener = build_opener(redirect({safe_host(config['listing_url'])}),
                                   HTTPCookieProcessor(cookies))
        fallback = {'kdb': self._resolve_kdb_dns, 'geps': self._resolve_geps_dns}.get(config['institution_id'])
        self.ipv4_opener = build_opener(OfficialRedirect({safe_host(config['listing_url'])}),
                                        HTTPCookieProcessor(cookies), IPv4HTTPSHandler(
                                            fallback_resolver=fallback))

    def _resolve_kdb_dns(self, host, port, timeout):
        rows = resolve_kdb_ipv4(host, port, timeout)
        self.alternate_dns_lookups += 1
        return rows

    def _resolve_geps_dns(self, host, port, timeout):
        rows = resolve_geps_ipv4(host, port, timeout)
        self.alternate_dns_lookups += 1
        return rows

    def _sema_regional(self, url, referer):
        token = os.environ.get('LP_SOURCE_WORKER_TOKEN', '')
        if not token:
            raise ValueError('SEMA runner access blocked; regional transport unavailable')
        raw = fetch_sema(url, referer, token)
        self.regional_fetches += 1
        return raw

    def __call__(self, url, referer=None):
        _same_host(url, self.config)
        if self.config['institution_id'] == 'kfinco':
            try:
                from .discover_kfinco_originals import native_tls_fetch, _fetch_with_retry
            except ImportError:
                from discover_kfinco_originals import native_tls_fetch, _fetch_with_retry
            if not hasattr(self, '_kfinco_retry_budget'):
                self._kfinco_retry_budget = [4]
            request_url = kfinco.detail_request(url) if urlsplit(url).path.startswith('/pr/notice/detail/') else url
            return _fetch_with_retry(native_tls_fetch, request_url, self._kfinco_retry_budget)
        headers = request_headers(referer)
        request_url, request_data = url, None
        planner = (nh if self.config['institution_id']=='nh_central' and re.fullmatch(r'/ecenter/(notice|bid)/\1(?:List|View)\.do',urlsplit(url).path) else
                   suhyup if self.config['institution_id']=='suhyup' and urlsplit(url).path==suhyup.LANDING else
                   nps if self.config['institution_id']=='nps' and urlsplit(url).path in {nps.LIST,nps.DETAIL}
                   else cwma if self.config['institution_id']=='cwma' and urlsplit(url).path=='/board.do' else None)
        if planner:
            kwargs={}
            if planner is suhyup and urlsplit(url).query:
                suhyup.validate(url,self.config)
                if not hasattr(self,'_suhyup_fields'):
                    root=self(suhyup.BASE+suhyup.LANDING)
                    self._suhyup_fields=suhyup.search_fields(_html(root))
                kwargs['fields']=self._suhyup_fields
            plan = planner.request_plan(url,self.config,**kwargs)
            request_url = plan['url']
            if plan['fields'] is not None:
                request_data = (json.dumps(plan['fields'],ensure_ascii=False) if plan['encoding']=='json'
                                else urlencode(plan['fields'])).encode('utf-8')
                headers['Content-Type'] = ('application/json;' if plan['encoding']=='json'
                                           else 'application/x-www-form-urlencoded; charset=UTF-8')
                headers['Origin'] = planner.BASE
        native_ipv4 = False
        dns_ipv4 = False
        if self.config['institution_id'] == 'sema' and self.sema_runner_dropped:
            # 12/5 B-8a: after both direct attempts of one request were dropped,
            # the rest of the same run reads SEMA through Seoul (like B-8b KOFIA).
            return self._sema_regional(url, referer)
        for attempt in range(2):
            if native_ipv4:
                try:
                    raw = fetch_cu_ipv4(url, referer)
                except CuDnsError:
                    token = os.environ.get('LP_SOURCE_WORKER_TOKEN', '')
                    if not token:
                        raise
                    # Only the first typed resolver failure and curl exit 6
                    # permit one regional request after two direct attempts.
                    raw = fetch_cu(url, referer, token)
                    self.regional_fetches += 1
                    return raw
                self.native_ipv4_fetches += 1
                return raw
            try:
                opener = self.ipv4_opener if dns_ipv4 else self.opener
                with opener.open(Request(request_url, data=request_data, headers=headers), timeout=20) as response:
                    raw = response.read(MAX_BYTES + 1)
                    if len(raw) > MAX_BYTES:
                        raise ValueError('official response exceeds 12 MiB')
                    if self.config['institution_id'] == 'sema' and sema_block_page(raw):
                        return self._sema_regional(url, referer)
                    if dns_ipv4:
                        self.dns_ipv4_fetches += 1
                    return raw
            except SemaRunnerBlocked:
                return self._sema_regional(url, referer)
            except (TimeoutError, ConnectionError, URLError) as exc:
                # Certificate/HTTP validation failures are not transient retries.
                transient = isinstance(exc, (TimeoutError, ConnectionError))
                if isinstance(exc, HTTPError):
                    if self.config['institution_id'] == 'sema' and exc.code == 410:
                        return self._sema_regional(url, referer)
                    token = os.environ.get('LP_SOURCE_WORKER_TOKEN', '')
                    if (self.config['institution_id'] == 'kfcc' and exc.code == 400 and token
                            and b'Request Blocked' in exc.read(4096)):
                        raw = fetch_kfcc(url, referer, token)
                        self.regional_fetches += 1
                        return raw
                    transient = exc.code in {408, 429, 500, 502, 503, 504}
                elif isinstance(exc, URLError):
                    transient = transient_dns(exc) or isinstance(exc.reason, (TimeoutError, ConnectionError))
                # Use the existing second direct attempt; CU DNS may then use one regional request.
                # An ordinary timeout/HTTP/TLS/content error cannot select it.
                native_ipv4 = self.config['institution_id'] == 'cu' and transient_dns(exc)
                dns_ipv4 = transient_dns(exc) and not native_ipv4
                if (attempt and self.config['institution_id'] == 'sema' and sema_connection_dropped(exc)
                        and os.environ.get('LP_SOURCE_WORKER_TOKEN', '')):
                    self.sema_runner_dropped = True
                    return self._sema_regional(url, referer)
                if attempt or not transient:
                    raise
                time.sleep(1)


def _extraction_version(record):
    version = record.get('attachment_extraction_version', 1)
    if type(version) is not int or version not in {1, 2, 3}:
        raise ValueError('unsupported attachment extraction version')
    return version


def _document_text(raw, version):
    try:
        result = extract_attachment(raw)
    except ValueError as exc:
        if (version != 2 or not raw.startswith(b'%PDF-')
                or str(exc) != 'Attachment has no readable body or exceeds text limit'):
            raise
        result = {'format': 'pdf', 'text': ''}
    text = result['text']
    if version == 2 and result['format'] == 'pdf':
        # Scans can carry a repeated text watermark without a readable body.
        # Deduplicate lines before deciding whether the text layer is usable.
        unique = '\n'.join(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))
        if len(unique) < 160:
            text = '\n'.join(page['text'] for page in recognize_pdf(raw)['pages'])
            if len(text.strip()) < 160:
                raise ValueError('scanned offering PDF has insufficient readable text')
    return result['format'], text


def attachment_text(raw, name, *, extraction_version=1):
    """Replay versioned byte proofs; fresh file selection uses current policy."""
    _extraction_version({'attachment_extraction_version': extraction_version})
    if extraction_version == 3:
        return '' if is_submission_form_v2(name) else extract_attachment(raw, pdf_layout=True)['text']
    if (is_form(name) if extraction_version==1 else is_submission_form_v2(name)):
        return ''
    kind, text = _document_text(raw, extraction_version)
    if kind != 'zip':
        return '' if extraction_version==2 and is_submission_text(text) else text
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = archive.infolist()
        if (len(files) > 20 or sum(f.file_size for f in files) > 32 * 1024 * 1024
                or len({f.filename for f in files}) != len(files)):
            raise ValueError('offering ZIP exceeds bounded extraction limits')
        texts = []; template_only = False
        for item in files:
            member_name = item.filename
            if not item.flag_bits & 0x800:
                try:
                    member_name = member_name.encode('cp437').decode('cp949')
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
            if item.flag_bits & 1 or item.file_size > MAX_BYTES:
                raise ValueError('encrypted or oversized ZIP document')
            form = is_form(member_name) if extraction_version==1 else is_submission_form_v2(member_name)
            if (form or item.is_dir()
                    or not re.search(r'\.(pdf|hwp|hwpx|docx)$', member_name, re.I)):
                continue
            # Archives can include useful historical references; only a labelled
            # offering document is evidence about this recruitment.
            offering = r'공고|선정계획|모집' if extraction_version==1 else r'공고|선정계획|모집|제안요청서|제안서\s*요청서|(?i:rfp)'
            if not re.search(offering, member_name):
                continue
            text = _document_text(archive.read(item), extraction_version)[1]
            if extraction_version==2 and is_submission_text(text):
                template_only=True
                continue
            if text:
                texts.append(text)
        if not texts:
            if template_only:return ''
            raise ValueError('offering ZIP has no readable labelled offering document')
        return '\n'.join(texts)


def _html(raw):
    html = decode_html(raw)
    if '</html>' not in html.lower():
        raise ValueError('incomplete official HTML')
    return html


def _detail(html, url, config, resolution=None):
    parser = adapter(config)
    request = getattr(parser, 'attachment_request', lambda *a: None)(html, url, config)
    kwargs = {}
    if resolution is not None:
        kind = 'attachment_listing' if config['institution_id']=='mmaa' else 'resolver_script'
        if (not request or set(resolution) != {'url','text','sha256','kind'}
                or resolution['url'] != request or resolution['kind'] != kind
                or digest(resolution['text']) != resolution['sha256']):
            raise ValueError('Official attachment resolver receipt mismatch')
        _same_host(request, config)
        kwargs[kind] = resolution['text']
    return parser.parse_detail(html, url, config, **kwargs)


def fetch_notice(row, listing_receipt, config, fetch, checked_at, resolver_cache, holds, coverage=None):
    """One official notice: detail page, attachment resolver, attachments. Shared by
    the daily collector and the 2020+ history collector; raises when the detail
    cannot be confirmed against its listing row."""
    institution = config['institution_id']
    coverage = coverage if coverage is not None else {'detail_count': 0, 'attachment_count': 0}
    raw = fetch(row['url'], listing_receipt['url'])
    html = raw.decode('utf-8') if config.get('response_format') == 'json' else _html(raw)
    resolution = None
    request = getattr(adapter(config), 'attachment_request', lambda *a: None)(html, row['url'], config)
    if request:
        try:
            _same_host(request, config)
            if request not in resolver_cache:
                text = decode_html(fetch(request, row['url']))
                resolver_cache[request] = {'url':request,'text':text,'sha256':digest(text),
                    'kind':'attachment_listing' if institution=='mmaa' else 'resolver_script'}
            resolution = resolver_cache[request]
        except Exception as error:
            holds.append({'institution_id':institution,'stage':'institution_attachment_discovery',
                          'notice_url':row['url'],'url':request,'error':str(error)})
    detail = _detail(html, row['url'], config, resolution)
    titles_match = getattr(adapter(config), 'titles_match', lambda a,b: a==b)
    if detail['date'] != row['date'] or not titles_match(row['title'], detail['title']):
        raise ValueError('official listing/detail title or date differs')
    n = {**detail, 'institution_id': institution, 'source_id': row['source_id'],
         **({'channel_id': config['channel_id']} if 'channel_id' in config else {}),
         'url': row['url'], 'checked_at': checked_at, 'source_channel': 'institution_board',
         'discovery_provenance': {'kind': 'institution_board_v1',
             'listing': listing_receipt, 'detail_html': html, 'detail_sha256': digest(html)},
         'attachment_hashes': {}, 'attachment_texts': {}, 'attachment_bytes': {}}
    if resolution is not None:
        n['discovery_provenance']['attachment_resolution'] = resolution
    version = _extraction_version(config)
    if version != 1:
        n['attachment_extraction_version'] = version
    n['sha256'] = original_body_hash(n)
    coverage['detail_count'] = coverage.get('detail_count', 0) + 1
    # Unrelated investment boards remain discoverable, but their
    # files cannot qualify the offered PE scope accidentally.
    outside = (classify_scope(n['title'], n['title']) in {'outside', 'vc_only'}
               or procurement_reason(n['title'],n['body']) is not None)
    if not outside:
        for item in n['attachments'][:6]:
            if is_submission_form(item['name']):
                continue
            try:
                raw = fetch(item['url'], n['url'])
                text = (attachment_text(raw,item['name'],extraction_version=version) if version != 1
                        else attachment_text(raw,item['name']))
                n['attachment_bytes'][item['url']] = base64.b64encode(raw).decode('ascii')
                n['attachment_hashes'][item['url']] = digest(raw)
                if text:
                    n['attachment_texts'][item['url']] = text
                coverage['attachment_count'] = coverage.get('attachment_count', 0) + 1
            except Exception as exc:
                holds.append({'institution_id': institution, 'stage': 'institution_attachment',
                              'url': item['url'], 'notice_url': n['url'], 'error': str(exc)})
    return n


def years_back(day, years):
    """The same calendar day `years` years earlier (29 Feb becomes 28 Feb)."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def window_start(config, checked_at):
    """First listing date a channel checks.

    A fixed `since` wins, then `lookback_days`. Otherwise `history_years` counts back from the same
    day (KST), so the window moves one day at a time and never drops a whole year on 1 January
    (decided 2027-01-01: the calendar-year cut had left the KDB board with 0 checked notices).
    """
    if config.get('since'):
        return date.fromisoformat(config['since']).isoformat()
    day = datetime.fromisoformat(checked_at.replace('Z', '+00:00')).astimezone(ZoneInfo('Asia/Seoul')).date()
    if config.get('lookback_days'):
        return (day - timedelta(days=config['lookback_days'] - 1)).isoformat()
    return years_back(day, config.get('history_years', 4)).isoformat()


def collect(configs=None, fetch_factory=Session, checked_at=None, retry_failures=True):
    checked_at = checked_at or datetime.now(timezone.utc).isoformat()
    result = {'checked_at': checked_at, 'notices': [], 'holds': [], 'coverage': {}}
    configs = load_configs() if configs is None else configs
    shared_listings = {}
    resolver_cache = {}
    for institution, config in configs.items():
        first_hold = len(result['holds'])
        fetch = fetch_factory(config)
        receipts, candidates = {}, {}
        coverage = {'listing_pages': [], 'detail_count': 0, 'attachment_count': 0,
                    'history_years': config.get('history_years', 4)}
        result['coverage'][institution] = coverage
        stopped_searches = set()
        seen_by_search = {}
        cutoff = window_start(config, checked_at)
        observed_day = datetime.fromisoformat(checked_at.replace('Z', '+00:00')).astimezone(ZoneInfo('Asia/Seoul')).date()
        if config.get('since'):
            coverage.update(since=cutoff)
        elif config.get('lookback_days'):
            coverage.update(lookback_days=config['lookback_days'], window_start=cutoff, window_end=observed_day.isoformat())
        else:
            coverage.update(window_start=cutoff, window_end=observed_day.isoformat())
        urls = list(listing_urls(config))
        for url in urls:
            search = parse_qsl(urlsplit(url).query, encoding=getattr(adapter(config), 'QUERY_ENCODING', 'utf-8'), errors='strict')
            search = next((value for key, value in search if key == config.get('search_param')), '')
            stream=(urlsplit(url).path,search) if institution=='nh_central' else search
            cursor_walk = getattr(adapter(config), 'next_listing_url', None)
            if cursor_walk:
                stream = adapter(config).listing_stream(url, config)
            if stream in stopped_searches:
                continue
            try:
                if institution in {'moel_eif', 'moel_iaci'} and url in shared_listings:
                    raw = shared_listings[url]
                else:
                    raw = fetch(url, config['listing_url'])
                    if institution in {'moel_eif', 'moel_iaci'}:
                        shared_listings[url] = raw
                html = (raw.decode('utf-8') if institution == 'kdb' or config.get('response_format') in {'json', 'html_fragment'} else
                        decode_html(raw) if institution == 'nps' else _html(raw))
                rows = adapter(config).parse_listing(html, url, config)
                receipt_html = html
                listing_coverage = {'url': url, 'count': len(rows)}
                if institution == 'kfinco':
                    _, restricted, raw_count, _ = kfinco.listing_parts(html, url, config)
                    result['holds'].extend({'institution_id': institution, 'stage': 'institution_restricted', **h}
                                           for h in restricted)
                    listing_coverage.update(raw_count=raw_count, restricted_count=len(restricted))
                    receipt_html = kfinco.listing_receipt(html, url, config)
                receipts[url] = {'url': url, 'html': receipt_html, 'sha256': digest(receipt_html)}
                if institution == 'kfinco':
                    receipts[url]['response_sha256'] = digest(raw)
                coverage['listing_pages'].append(listing_coverage)
                if bounded(config):
                    seen = seen_by_search.setdefault(stream, set())
                    identities = {row['source_id'] for row in rows}
                    if rows and not identities - seen:
                        raise ValueError(institution + ' listing repeated before observed history boundary')
                    seen.update(identities)
                    current_page = int(dict(parse_qsl(urlsplit(url).query))[config['page_param']])
                    final_page = adapter(config).last_page(html, url, config)
                    regular = [row for row in rows if not row.get('pinned')]
                    older = cutoff and regular and all(row['date'] < cutoff for row in regular)
                    if current_page == final_page or older:
                        stopped_searches.add(stream)
                        coverage.setdefault('listing_boundaries', []).append({'search': search, 'page': current_page,
                            'boundary': 'observed_older_page' if older else 'observed_final_page'})
                    elif current_page == config['pages']:
                        result['holds'].append({'institution_id': institution, 'stage': 'institution_depth',
                                               'error': institution + ' configured listing limit reached before history boundary'})
                    elif cursor_walk:
                        next_url = cursor_walk(html, url, config)
                        if next_url:
                            if next_url in urls:
                                raise ValueError('official cursor listing repeated before boundary')
                            urls.append(next_url)
                if institution == 'pck_pension':
                    current_page = int(dict(parse_qsl(urlsplit(url).query))[config['page_param']])
                    final_page = pck.last_page(html, url, config)
                    regular = [row for row in rows if not row.get('pinned')]
                    older = regular and all(row['date'] < cutoff for row in regular)
                    if current_page == final_page or older:
                        stopped_searches.add(stream)
                        coverage.setdefault('listing_boundaries', []).append({'search': search, 'page': current_page,
                            'boundary': 'observed_older_page' if older else 'observed_final_page'})
                    elif current_page == config['pages']:
                        result['holds'].append({'institution_id': institution, 'stage': 'institution_depth',
                                               'error': 'PCK configured listing limit reached before history boundary'})
                for row in rows:
                    if 'institution_id' in row and row['institution_id'] != config['institution_id']:
                        continue
                    if ((re.search(r'위탁|운용사|블라인드|PEF?|사모|선정', row['title'], re.I)
                             or institution in {'kdb', 'ibk'} and re.search(r'출자사업|펀드', row['title'])
                             or re.search(r'(?:출자|펀드).*(?:공고|모집|공모|요청|결과)', row['title']))
                            and classify_scope(row['title'], row['title']) != 'outside'):
                        if row['date'] >= cutoff:
                            key = row['source_id'] if bounded(config) else row['url']
                            previous = candidates.get(key)
                            if previous and any(previous[0][k] != row[k] for k in ('title', 'date')):
                                raise ValueError('Conflicting official listing identity metadata')
                            candidates.setdefault(key, (row, url))
                        else:
                            coverage['older_rows_skipped'] = coverage.get('older_rows_skipped', 0) + 1
            except Exception as exc:
                if bounded(config):
                    stopped_searches.add(stream)
                failure = {'institution_id': institution, 'stage': 'institution_listing', 'url': url, 'error': str(exc)}
                if isinstance(exc, HTTPError):
                    response_url = exc.geturl()
                    try:
                        _same_host(response_url, config)
                    except ValueError:
                        pass
                    else:
                        failure.update(http_status=exc.code, response_url=response_url)
                        if institution == 'kamco' and exc.code == 404 and urlsplit(response_url).path == '/error/system_work.html':
                            failure.update(failure_kind='official_maintenance', reason='공식 사이트 점검 안내로 이동')
                result['holds'].append(failure)
                if failure.get('failure_kind') == 'official_maintenance':
                    break
        ordered = sorted(candidates.values(), key=lambda item: (item[0]['date'], item[0]['url']), reverse=True)
        limit = config.get('max_details', MAX_DETAILS)
        coverage['candidate_count'] = len(ordered)
        coverage['detail_budget'] = limit
        if len(ordered) > limit:
            result['holds'].append({'institution_id': institution, 'stage': 'institution_depth',
                                    'error': 'detail budget reached; older candidates retained in listing receipts'})
        for row, listing_url in ordered[:limit]:
            try:
                n = fetch_notice(row, receipts[listing_url], config, fetch, checked_at, resolver_cache, result['holds'], coverage)
                result['notices'].append(validate_notice(n, checked_at, config))
            except kfinco.RestrictedNotice as exc:
                result['holds'].append({'institution_id': institution, 'stage': 'institution_restricted',
                                        'source_id': exc.source_id, 'url': exc.url, 'reason': 'owner_closed'})
            except Exception as exc:
                result['holds'].append({'institution_id': institution, 'stage': 'institution_detail',
                                        'url': row['url'], 'error': str(exc)})
        coverage['regional_fetch_count'] = getattr(fetch, 'regional_fetches', 0)
        coverage['native_ipv4_fetch_count'] = getattr(fetch, 'native_ipv4_fetches', 0)
        coverage['dns_ipv4_fetch_count'] = getattr(fetch, 'dns_ipv4_fetches', 0)
        coverage['alternate_dns_lookup_count'] = getattr(fetch, 'alternate_dns_lookups', 0)
        if 'channel_id' in config:
            # A second channel's holds name the fund (health reports) and the channel (retries).
            for hold in result['holds'][first_hold:]:
                hold.update(institution_id=config['institution_id'], channel_id=config['channel_id'])
    return retry_failed_sources(result, configs, fetch_factory, checked_at=checked_at) if retry_failures else result


def retry_failed_sources(report, configs=None, fetch_factory=Session, checked_at=None):
    """One fresh session for at most two failed issuers; retain both attempts."""
    configs = load_configs() if configs is None else configs
    failed = list(dict.fromkeys(h.get('channel_id', h.get('institution_id')) for h in report.get('holds', [])
                  if h.get('stage') in {'institution_listing', 'institution_detail'}
                  and h.get('failure_kind') != 'official_maintenance'
                  and h.get('channel_id', h.get('institution_id')) in configs))[:2]
    if not failed:
        return report
    result = copy.deepcopy(report)
    stamp = checked_at or datetime.now(timezone.utc).isoformat()
    retried = collect({i: configs[i] for i in failed}, fetch_factory=fetch_factory,
                      checked_at=stamp, retry_failures=False)
    notices = {n['url']: n for n in result['notices']}
    notices.update({n['url']: n for n in retried['notices']})
    result['notices'] = list(notices.values())
    history = result.setdefault('retry_history', [])
    for institution in failed:
        history.append({'institution_id': institution, 'retried_at': datetime.now(timezone.utc).isoformat(),
                        'previous_checked_at': report['checked_at'],
                        'previous_holds': [h for h in report['holds'] if h.get('channel_id', h.get('institution_id')) == institution],
                        'previous_coverage': copy.deepcopy(report['coverage'].get(institution, {}))})
        result['coverage'][institution] = retried['coverage'][institution]
    result['holds'] = [h for h in report['holds'] if h.get('channel_id', h.get('institution_id')) not in failed] + retried['holds']
    result['initial_checked_at'] = report.get('initial_checked_at', report['checked_at'])
    result['checked_at'] = retried['checked_at']
    return result


def _history_listing_ok(url, config):
    try:
        _same_host(url, config)
    except ValueError:
        return False
    daily = {urlsplit(u).path for u in listing_receipt_urls(config)} | {urlsplit(config['listing_url']).path}
    return urlsplit(url).path in daily


def validate_notice(raw, checked_at, config=None, *, history_listing=False, require_attachment_bytes=True,
                    title_match=None):
    """history_listing: the listing page came from the 2020+ history walk (deep pages of
    the same official board), so it is checked by host and board route, not by the
    daily configured page set.

    require_attachment_bytes=False (history notices kept in state, 2026-11-15): the
    state is near its size bound, so history notices keep attachment hashes and the text
    extracted from the bytes in the collecting run, not the bytes. Every page receipt,
    the adapter re-parse and the body hash are still checked; attachments must have been
    observed on the detail receipt."""
    n = copy.deepcopy(raw)
    version = _extraction_version(n)
    config = config or load_configs()[channel_key(n)]
    if (n['institution_id'] != config['institution_id'] or n.get('channel_id') != config.get('channel_id')
            or n['source_channel'] != 'institution_board'):
        raise ValueError('institution collection identity mismatch')
    _same_host(n['url'], config)
    proof = n['discovery_provenance']
    listing = proof['listing']
    allowed = getattr(adapter(config), 'listing_url_allowed', None)
    allowed_listing = (allowed(listing['url'], config) if allowed else
                       _history_listing_ok(listing['url'], config) if history_listing else
                       listing['url'] in listing_receipt_urls(config))
    if (proof['kind'] != 'institution_board_v1' or not allowed_listing
            or digest(listing['html']) != listing['sha256']
            or digest(proof['detail_html']) != proof['detail_sha256']):
        raise ValueError('institution source receipt mismatch')
    rows = adapter(config).parse_listing(listing['html'], listing['url'], config)
    if bounded(config):
        adapter(config).last_page(listing['html'], listing['url'], config)
    detail = _detail(proof['detail_html'], n['url'], config, proof.get('attachment_resolution'))
    titles_match = title_match or getattr(adapter(config), 'titles_match', lambda a,b: a==b)
    if not any(all(row[k] == n[k] for k in ('url', 'date', 'source_id')) and titles_match(row['title'], n['title']) for row in rows):
        raise ValueError('notice was not observed on the configured official listing')
    if any(n[k] != detail[k] for k in ('title', 'date', 'body', 'attachments')):
        raise ValueError('notice differs from official detail receipt')
    if n['institution_id']=='nh_central' and any(n.get(k)!=detail.get(k) for k in ('article_department','issuer_evidence')):
        raise ValueError('NH article-local issuer evidence differs from source')
    if n['institution_id'] in {'pck_pension','kfinco'} and n.get('related_notice_urls', []) != detail['related_notice_urls']:
        raise ValueError('Related notice links differ from official body receipt')
    observed = datetime.fromisoformat(n['checked_at'].replace('Z', '+00:00'))
    limit = datetime.fromisoformat(checked_at.replace('Z', '+00:00'))
    if (observed.tzinfo is None or limit.tzinfo is None or observed > limit
            or date.fromisoformat(n['date']) > observed.date()):
        raise ValueError('invalid institution notice observation/publication date')
    if not n['body'].strip() or original_body_hash(n) != n['sha256']:
        raise ValueError('invalid official notice body hash')
    observed_attachments = {a['url']: a['name'] for a in detail['attachments']}
    if not require_attachment_bytes:
        if n.get('attachment_bytes') or not set(n['attachment_texts']) <= set(n['attachment_hashes']) \
                or not set(n['attachment_hashes']) <= set(observed_attachments) \
                or not all(re.fullmatch('[0-9a-f]{64}', h) for h in n['attachment_hashes'].values()):
            raise ValueError('history attachment proof maps differ')
        for url in n['attachment_hashes']:
            _same_host(url, config)
        return n
    if set(n['attachment_bytes']) != set(n['attachment_hashes']) or not set(n['attachment_texts']) <= set(n['attachment_bytes']):
        raise ValueError('attachment proof maps differ')
    for url, encoded in n['attachment_bytes'].items():
        _same_host(url, config)
        if url not in observed_attachments or len(encoded) > (MAX_BYTES + 2) // 3 * 4:
            raise ValueError('unobserved or oversized institution attachment')
        content = base64.b64decode(encoded, validate=True)
        if digest(content) != n['attachment_hashes'][url]:
            raise ValueError('institution attachment fingerprint mismatch')
        text=(attachment_text(content,observed_attachments[url],extraction_version=version) if version != 1
              else attachment_text(content,observed_attachments[url]))
        if text != n['attachment_texts'].get(url, ''):
            raise ValueError('institution attachment text does not match source bytes')
    return n


def update_catalog(current, incoming, checked_at):
    retained, holds = {}, copy.deepcopy((incoming or {}).get('holds', []))
    for raw in current.get('institution_notices', []) + (incoming or {}).get('notices', []):
        try:
            n = validate_notice(raw, checked_at)
            previous = retained.get(n['url'])
            if (previous and previous['sha256'] == n['sha256']
                    and set(n['attachment_texts']) < set(previous['attachment_texts'])
                    and all(n['attachment_hashes'][u] == previous['attachment_hashes'].get(u)
                            for u in n['attachment_hashes'])):
                continue
            retained[n['url']] = n
        except OcrUnavailable:
            # A runner without Vision OCR (the Ubuntu fallback when no macOS runner was given)
            # cannot re-read a scanned original. That is '못 읽음', not a wrong original: the
            # stored notice stays as it was, and a new scanned notice waits for a macOS run.
            if raw in current.get('institution_notices', []) and raw.get('url') not in retained:
                retained[raw['url']] = copy.deepcopy(raw)
            holds.append({'stage': 'institution_unread', 'url': raw.get('url'),
                          'error': '못 읽음: 스캔 원문을 다시 읽을 OCR이 없는 실행기; 직전 자료 유지'})
        except (ValueError, KeyError, TypeError) as exc:
            holds.append({'stage': 'institution_validation', 'url': raw.get('url'), 'error': str(exc)})
    previous = current.get('institution_collection_coverage') or {}
    coverage = copy.deepcopy((incoming or {}).get('coverage', previous))
    if incoming:
        # Judged here, at publication, against the stored baseline of each board (lp_board_shrink).
        coverage = shrink.judge_all(previous, coverage, str(checked_at)[:10])
    return {'institution_notices': list(retained.values()), 'institution_collection_holds': holds,
            'institution_collection_coverage': coverage}


def merge_eif_ocio_report(report, eif, *, missing_reason='EIF OCIO collection artifact is missing'):
    """Join the separately collected EIF OCIO report without replacing other sources."""
    channel = 'moel_eif_ocio'
    if channel in report['coverage']:
        raise ValueError('duplicate EIF OCIO collection')
    if eif is None:
        return {**report, 'holds': [*report['holds'], {
            'institution_id': 'moel_eif', 'channel_id': channel, 'stage': 'institution_listing',
            'error': missing_reason,
        }]}
    if set(eif['coverage']) != {channel} or any(
            n.get('institution_id') != 'moel_eif' or n.get('channel_id') != channel
            for n in (*eif['notices'], *eif['holds'])):
        raise ValueError('unexpected source in EIF OCIO collection')
    checked_at = max((report['checked_at'], eif['checked_at']), key=datetime.fromisoformat)
    combined = {**report, 'checked_at': checked_at,
                'notices': [*report['notices'], *eif['notices']],
                'holds': [*report['holds'], *eif['holds']],
                'coverage': {**report['coverage'], **eif['coverage']}}
    if 'retry_history' in report or 'retry_history' in eif:
        combined['retry_history'] = [*report.get('retry_history', []), *eif.get('retry_history', [])]
    return combined


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--institution', choices=sorted(load_configs(include_pending=True)), help='Verify one configured or pending institution without publication')
    parser.add_argument('--eif-ocio-report', type=Path, help='Collect other channels and add the separately collected EIF OCIO report')
    parser.add_argument('--stand-in', action='store_true', help='Run in place of a job that got no runner: skip boards that declined automated reading')
    args = parser.parse_args()
    if args.institution and args.stand_in:
        parser.error('a stand-in run reads every allowed board')
    if args.institution and args.eif_ocio_report:
        parser.error('single-channel verification and a separate EIF report are mutually exclusive')
    configs = ({args.institution: load_configs(include_pending=True)[args.institution]}
               if args.institution else load_configs())
    if args.eif_ocio_report:
        configs.pop('moel_eif_ocio', None)
    result = collect_as_stand_in(configs) if args.stand_in else collect(configs)
    if args.eif_ocio_report:
        try:
            eif = json.loads(args.eif_ocio_report.read_text()) if args.eif_ocio_report.is_file() else None
            result = merge_eif_ocio_report(result, eif)
        except (OSError, KeyError, TypeError, ValueError):
            result = merge_eif_ocio_report(result, None, missing_reason='EIF OCIO collection artifact is invalid')
    args.output.write_text(json.dumps(result, ensure_ascii=False))
    print(json.dumps({'notices': len(result['notices']), 'holds': len(result['holds']),
                      'coverage': result['coverage']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
