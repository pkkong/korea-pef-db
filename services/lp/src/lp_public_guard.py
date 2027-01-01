"""What a reviewed LP data file may not carry, because this repository is public.

* No quoted text from a site the project does not quote: institutions that refused reading and the
  press it does not read. Such a source keeps its address and a SHA-256 fingerprint only.
* No quote without an address: where it came from must be checkable.
* The fields that give reasons (basis, evidence, until, note) may say in our words what was taken from
  such a site, with its figures, but not carry its wording: a passage in quote marks that still has
  eight letters or more once figures, units and limit words are taken out. The shown text of a
  program (text, items, labels) is not checked here (decided 2027-01-01).
* Only reviewed data files bound for this public repository are checked. Collecting and storing are
  never stopped by this list.
* No contact: phone numbers in any written form (area code, 15xx/16xx/18xx with a dash, dot or space,
  +82, a local number without area code) and mail addresses, '(at)' and '[at]' spellings included. Amounts, dates, notice numbers and addresses inside URLs are
  not contacts.
* No internal role, session or local path.

`problems(value)` lists what is wrong (kind and where); an empty list means the value may be published.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

UNQUOTED_HOSTS = (
    # Institutions that refused reading (2026-12-31).
    'sema.or.kr', 'geps.or.kr', 'tp.or.kr', 'cwma.or.kr', 'kexim.go.kr', 'koreaexim.go.kr', 'mmaa.or.kr',
    'ibk.co.kr', 'ktcu.or.kr', 'kfcc.co.kr', 'kfinco.co.kr', 'kamco.or.kr', 'kgrowth.or.kr',
    'samsungfund.com',
    # Refused on 2027-01-01 (HTTP 403 on the 고용노동부 listing that the 산재·고용보험 funds post on).
    'moel.go.kr',
    # Press the project does not read or quote.
    'investchosun.com', 'kvca.or.kr', 'fnnews.com', 'bloter.net', 'ajunews.com', 'inews24.com',
    'bizhankook.com', 'g-enews.com', 'thebell.co.kr', 'edaily.co.kr', 'newstopkorea.com', 'newstof.com',
    'asiae.co.kr', 'mk.co.kr', 'mt.co.kr', 'sedaily.com', 'topdaily.kr', 'nate.com', 'v.daum.net',
    'newstomato.com', 'metroseoul.co.kr', 'daolpe.com', 'curiouspe.com', 'linkedin.com', 'biz.chosun.com')
QUOTE_KEYS = ('quote', 'excerpt', 'snippet')
NOTE_KEYS = ('basis', 'evidence', 'until', 'note')
QUOTED = re.compile(r"'([^']+)'|\"([^\"]+)\"|‘([^’]+)’|“([^”]+)”|「([^」]+)」|『([^』]+)』")
VALUE_WORDS = re.compile(r'[\d,.\s()·%~\-]|억원|만원|천원|억|원|이내|이하|내외|이상|개사|개|건|명')
URL = re.compile(r'https?://[^\s"\'<>|]+')
_NOT_AFTER = r'(?![\d,\-]|\s*(?:억|만|천|원|%|개|건|명|년|월|일|호|차|분|회|배))'
# Two round hundreds ('1000-2000', '1500 3000') are a range of figures, not a number to call.
_NOT_RANGE = r'(?!\d{1,2}00[\s.\-]\d{2}00(?!\d))'
PHONE = re.compile(
    r'\+82[\s.\-]?(?:\(0\)|0)?\(?\d{1,2}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{4}(?!\d)'
    r'|(?<![\d,.\-/:=#])(?:\(0\d{1,2}\)|0(?:2|[3-6][1-5]|70|1[016789]))[\s.\-)]*\d{3,4}[\s.\-]\d{4}' + _NOT_AFTER +
    r'|(?<![\d,.\-/:=#제])' + _NOT_RANGE + r'1(?:5|6|8)\d{2}[\s.\-]\d{4}' + _NOT_AFTER +
    r'|(?<![\d,.\-/:=#제(])' + _NOT_RANGE + r'(?!(?:19|20)\d\d-)[1-9]\d{2,3}-\d{4}' + _NOT_AFTER)
# Also the spelled-out forms: name(at)host(dot)kr, name [at] host.kr, a full-width ＠.
_AT, _DOT = r'(?:@|＠|\s*[(\[]at[)\]]\s*)', r'(?:\.|\s*[(\[]dot[)\]]\s*)'
MAIL = re.compile(r'[\w.+-]+' + _AT + r'[\w-]+(?:' + _DOT + r'[\w-]+)*' + _DOT + r'[a-z]{2,}', re.I)
INTERNAL = re.compile(r'\bCEO\b|대표님|(?:LP|GP|브리프|디자인|운영|품질관리|딜리서치)팀|\bClaude\b|\bCodex\b'
                      r'|/Users/|/private/|/tmp/|side-session|scratchpad|worktree|claude/[a-z0-9-]+')


def unquoted(url):
    """True for an address on a site the project does not quote (http or https)."""
    if not isinstance(url, str) or not re.match(r'https?://', url):
        return False
    host = (urlparse(url).hostname or '').lower()
    return any(host == h or host.endswith('.' + h) for h in UNQUOTED_HOSTS)


def contacts(text):
    """Phone numbers and mail addresses in `text`, addresses inside URLs left out."""
    plain = URL.sub(' ', text)
    return PHONE.findall(plain) + MAIL.findall(plain)


def _source(item, inherited):
    """The address an item speaks for: any address among its own text values, else its parent's."""
    for value in item.values():
        if isinstance(value, str):
            found = URL.search(value)
            if found:
                return found.group(0)
    return inherited


def passages(text):
    """Quoted passages in `text` that are wording, not a value: 8+ letters left once figures, units and limit
    words are removed ('2,000억원 이내' is a value; a sentence of the notice is wording)."""
    found = [next(filter(None, m.groups())) for m in QUOTED.finditer(text)]
    return [q for q in found if len(VALUE_WORDS.sub('', q)) >= 8]


def _deep_source(value):
    """The first address anywhere below `value` (a field's reason speaks for its evidence)."""
    if isinstance(value, str):
        found = URL.search(value)
        return found.group(0) if found else None
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return next((s for s in map(_deep_source, items) if s), None)


def problems(value, path='', inherited=None):
    """[(kind, path)] for everything in `value` that may not be published."""
    found = []
    if isinstance(value, dict):
        source = _source(value, inherited)
        for key in QUOTE_KEYS:
            if isinstance(value.get(key), str) and value[key].strip():
                if source is None:
                    found.append(('quote without an address', f'{path}.{key}'))
                elif unquoted(source):
                    found.append(('quote from a site the project does not quote', f'{path}.{key}'))
        for key in NOTE_KEYS:
            if isinstance(value.get(key), str) and passages(value[key]):
                if unquoted(source or _deep_source(value)):
                    found.append(('wording from a site the project does not quote', f'{path}.{key}'))
        for key, item in value.items():
            found += problems(item, f'{path}.{key}', source)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found += problems(item, f'{path}[{index}]', inherited)
    elif isinstance(value, str):
        if contacts(value):
            found.append(('contact', path))
        if INTERNAL.search(value):
            found.append(('internal role or path', path))
    return found
