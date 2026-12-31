"""A collector's failure report: that institution's error, never '공고 0건'.

When a collector cannot read its source, it still writes its output file with no notices and an
``error``, so the publication keeps that institution's stored data and records the error and time,
while the other institutions are saved.

Neither the response nor its text is kept anywhere. The report says its fingerprint, size, status
code, host and path, received time, how long the page title is and whether it names the institution.
Where a path is given, the page's outline goes there: tag names in order with id and class, and the
number of characters in place of each text. Every other attribute, scripts, styles and comments are
left out, so the cause of a changed page can be read without anything a person wrote on it.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

MAX_KEPT_BYTES = 4 * 1024 * 1024
TAGS = frozenset("""a abbr address area article aside audio b base blockquote body br button canvas caption center
code col colgroup dd del details dialog div dl dt em embed fieldset figcaption figure font footer form frame
frameset h1 h2 h3 h4 h5 h6 head header hr html i iframe img input ins label legend li link main map meta nav
noscript object ol optgroup option p param picture pre progress q s section select small source span strike
strong sub summary sup svg table tbody td template textarea tfoot th thead time title tr track u ul video wbr""".split())
HIDDEN = ('script', 'style')
# An id or class is a short ASCII name; one that could hold a number or an address is not copied.
NAME = re.compile(r'(?!(?:[^0-9]*[0-9]){5})[A-Za-z][A-Za-z0-9_-]{0,63}')
OTHER = 'other'
PIECE = re.compile(r'\[[0-9]+\]|</?([a-z0-9]+)((?: id="[^"]*")?)((?: class="[^"]*")?)(?: /)?>|\n')
HEAD = re.compile(r'<!-- outline of sha256 [0-9a-f]{64} -->\n')
TITLE = re.compile(r'<title[^>]*>(.*?)</title>', re.I | re.S)


class _Outline(HTMLParser):
    """Reads a page as the collectors' own HTML reader does, and writes only its shape."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.hidden, self.letters = [], False, 0

    def _text(self):
        if self.letters:
            self.out.append(f'[{self.letters}]\n')
        self.letters = 0

    def _tag(self, tag, attrs, end):
        self._text()
        attrs = dict(attrs)
        line = f'<{tag if tag in TAGS else OTHER}'
        if 'id' in attrs:
            line += f' id="{_name(attrs["id"])}"'
        if 'class' in attrs:
            line += f' class="{" ".join(map(_name, (attrs["class"] or "").split()))}"'
        self.out.append(line + end)

    def handle_starttag(self, tag, attrs):
        if tag in HIDDEN:
            self.hidden = True
        else:
            self._tag(tag, attrs, '>\n')

    def handle_startendtag(self, tag, attrs):
        if tag not in HIDDEN:
            self._tag(tag, attrs, ' />\n')

    def handle_endtag(self, tag):
        if tag in HIDDEN:
            self.hidden = False
        else:
            self._text()
            self.out.append(f'</{tag if tag in TAGS else OTHER}>\n')

    def handle_data(self, data):
        if not self.hidden:
            self.letters += len(''.join(data.split()))


def _name(value):
    return value if NAME.fullmatch(value or '') else OTHER


def outline(raw: bytes) -> str:
    """The page's shape with no text of it: tags, ids, classes and text lengths."""
    page = _Outline()
    page.feed(decoded(raw))
    page.close()
    page._text()
    return f'<!-- outline of sha256 {hashlib.sha256(raw).hexdigest()} -->\n' + ''.join(page.out)


def is_outline(text: str) -> bool:
    """Whether a file holds nothing an outline may not hold; anything else is not uploaded."""
    head = HEAD.match(text)
    at = head.end() if head else -1
    while 0 <= at < len(text):
        piece = PIECE.match(text, at)
        if not piece:
            return False
        if piece[1]:
            names = re.findall(r'"([^"]*)"', piece[2] + piece[3])
            if piece[1] not in TAGS | {OTHER} or not all(NAME.fullmatch(n) for part in names for n in part.split()):
                return False
        at = piece.end()
    return at == len(text)


CHARSET = re.compile(rb'<meta[^>]+charset=["\']?([A-Za-z0-9_-]+)', re.I)


def decoded(raw: bytes) -> str:
    """The page's text in the charset it declares (EUC-KR/cp949 boards included)."""
    declared = CHARSET.search(raw[:65536])
    encodings = [declared[1].decode('ascii').lower()] if declared else []
    for encoding in encodings + ['utf-8', 'cp949']:
        try:
            return raw.decode('cp949' if encoding in ('euc-kr', 'ks_c_5601-1987') else encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode('utf-8', 'replace')


def page_title(raw: bytes) -> str:
    found = TITLE.search(decoded(raw[:65536] if len(raw) > MAX_KEPT_BYTES else raw))
    return re.sub(r'\s+', ' ', unescape(found[1])).strip() if found else ''


def address(url: str | None) -> str:
    """Host and path only: no query, no session part, nothing unusual."""
    parts = urlsplit(url or '')
    path = parts.path.split(';')[0]
    return (parts.hostname or '') + (path if re.fullmatch(r'[A-Za-z0-9/_.-]*', path) else '/' + OTHER)


class LastResponse:
    """Wraps a fetch function and remembers the last official response it returned."""

    def __init__(self, fetch):
        self.fetch, self.url, self.raw, self.meta, self.received_at = fetch, None, None, {}, None

    def __call__(self, url, *args, **kwargs):
        raw = self.fetch(url, *args, **kwargs)
        self.url, self.raw = url, raw if isinstance(raw, (bytes, bytearray)) else None
        # A fetch function may say the status code and final address of its last response.
        meta = getattr(self.fetch, 'last', None)
        self.meta = dict(meta) if isinstance(meta, dict) else {}
        self.received_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        return raw


def report(checked_at: str, error: BaseException, last: LastResponse | None = None,
           outline_path: Path | None = None, *, institution: str = '', board_id: str = '', **empty) -> dict:
    """The failure report; writes the last response's outline to `outline_path` when one is given."""
    value = {'checked_at': checked_at, 'notices': [], 'programs': [], 'holds': [],
             'error': f'{type(error).__name__}: {error}'[:500], **empty}
    if last is not None and last.raw is not None:
        raw = bytes(last.raw)
        title = page_title(raw)
        kept = bool(outline_path) and len(raw) <= MAX_KEPT_BYTES and b'\x00' not in raw and not raw.startswith((b'%PDF', b'PK\x03\x04'))
        value['failed_response'] = {
            'address': address(last.meta.get('final_url') or last.url), 'status': last.meta.get('status'),
            'received_at': last.received_at, 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
            'title_length': len(title), 'title_names_institution': bool(institution) and institution in title,
            'outline_kept': kept}
        if board_id:
            ids = _Ids(board_id)
            ids.feed(decoded(raw))
            value['failed_response']['elements_with_id'] = {board_id: ids.count}
        if kept:
            outline_path.parent.mkdir(parents=True, exist_ok=True)
            outline_path.write_text(outline(raw), encoding='utf-8')
    return value


class _Ids(HTMLParser):
    def __init__(self, wanted):
        super().__init__(convert_charrefs=True)
        self.wanted, self.count = wanted, 0

    def handle_starttag(self, tag, attrs):
        self.count += dict(attrs).get('id') == self.wanted


def write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False) + '\n')
    temporary.replace(path)
