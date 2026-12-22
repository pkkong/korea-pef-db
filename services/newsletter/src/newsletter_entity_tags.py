"""GP·LP display tags for Brief articles.

Tags are for readers: which managers (GP) and which investors (LP) an article
is about. They are computed from each article's title and summary when the
public archive is built, so every rebuild re-tags the whole rolling archive.

They do not feed article selection or section classification; those stay with
the daily pipeline.

Sources (docs/data_operating_model.md):
- GP: the published GP snapshot's directory page ``gps.html`` (GP -> Brief
  contract: ``gp-card`` ``data-name``/``data-url``/``data-active``), read
  read-only through Supabase REST, plus reviewed aliases in
  ``services/newsletter/data/news_gp_alias_overrides.csv``.
- LP: the repository's LP institution master ``data/lp_institutions.csv`` plus
  ``services/newsletter/data/news_lp_alias_overrides.csv``. No network.

Profile links (E-3): a tag links to the sibling service only when its
identity is unique -- a GP directory card with one ``gp-<id>.html`` profile, or
an LP institution whose page the published LP context lists. A Brief article
links to an LP program detail only when its single LP, its stage wording and
its date line up with exactly one official program stage in the published LP
context (``lp_public_notice_context()``, public key, read-only). Ambiguous
names keep their tag text and get no link.

When that context cannot be read, institution pages come from the public LP
institution directory (``institution-directory.html``) instead. The directory
has no official stage dates, so it never yields a program link; program links
an article already had are kept.

Verified public copies: a public GP or LP page is used only when it proves
which publication it is: the old apps send ``X-GP-Snapshot-Id`` / ``X-LP-Run``
headers, static sites put ``snapshot_id`` (GP) or ``run_id`` (LP) in their own
``/health.json``. When Supabase and both public copies fail, the build uses
``services/newsletter/data/published_directories.json``, the names, GP numbers
and institution codes of the last verified publication pinned by
``pin_public_directories.py``. It links only profiles and institution pages
that publication actually published.

Failure isolation: each source loads on its own. If one fails, articles keep
the tags of that kind they had in the previous archive, the other kind is still
tagged, and the Brief build never stops because of tagging.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from html import escape as html_escape, unescape
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[3]
LP_INSTITUTIONS_CSV = REPO_ROOT / "data" / "lp_institutions.csv"
LP_ALIAS_OVERRIDES = REPO_ROOT / "services" / "newsletter" / "data" / "news_lp_alias_overrides.csv"
GP_ALIAS_OVERRIDES = REPO_ROOT / "services" / "newsletter" / "data" / "news_gp_alias_overrides.csv"

MAX_GP_TAGS = 4
MAX_LP_TAGS = 3

# --- GP directory contract -------------------------------------------------

GP_DIRECTORY_CARD_RE = re.compile(r'<article class="gp-card"([^>]*)>')
GP_DIRECTORY_NAME_RE = re.compile(r'\bdata-name="([^"]+)"')
GP_DIRECTORY_URL_RE = re.compile(r'\bdata-url="gp-([0-9]+)[.]html"')
GP_DIRECTORY_ACTIVE_RE = re.compile(r'\bdata-active="1"')


def parse_gp_directory(page_html: str) -> list[tuple[str, str, bool, bool]]:
    """(ref, public name, has profile page, active) for every directory card."""
    entries: dict[str, tuple[str, str, bool, bool]] = {}
    profile_ids: dict[str, set[str]] = {}
    for match in GP_DIRECTORY_CARD_RE.finditer(page_html or ""):
        attrs = match.group(1)
        name_match = GP_DIRECTORY_NAME_RE.search(attrs)
        if not name_match:
            continue
        name = " ".join(unescape(name_match.group(1)).split())
        if not name:
            continue
        url_match = GP_DIRECTORY_URL_RE.search(attrs)
        active = bool(GP_DIRECTORY_ACTIVE_RE.search(attrs))
        if url_match:
            profile_ids.setdefault(name, set()).add(url_match.group(1))
            entries[name] = (f"gp:{url_match.group(1)}", name, True, active)
        elif name not in entries:
            entries[name] = (f"gp-name:{hashlib.sha1(name.encode('utf-8')).hexdigest()[:10]}", name, False, active)
    for name, ids in profile_ids.items():
        if len(ids) > 1:
            # Two profiles share one public name: tag the name, link neither.
            entries[name] = (f"gp-name:{hashlib.sha1(name.encode('utf-8')).hexdigest()[:10]}", name, False, entries[name][3])
    return list(entries.values())


# A directory with fewer cards than this is treated as broken, not as the GP
# market shrinking: the published 2025Q4 snapshot
# (fss-2025q4-ec864d1a2f16-db2a4b2451c4) lists 712 cards, and registered GPs
# change by tens per quarter, not hundreds. Below the floor the catalog reports
# GP unavailable, so every article keeps its previous GP tags and links instead
# of losing them to a truncated or placeholder page. A relative check against
# the last good catalog is not used because the build keeps no catalog state.
GP_DIRECTORY_MIN_CARDS = 500


def require_full_gp_directory(page_html: str, source: str) -> str:
    cards = len(GP_DIRECTORY_CARD_RE.findall(page_html or ""))
    if cards < GP_DIRECTORY_MIN_CARDS:
        raise LookupError(f"{source}_gp_directory_too_small:{cards}")
    return page_html


def fetch_gp_directory_html(timeout: int = 30) -> str:
    """gps.html of the published GP snapshot: REST, else the public GP site,
    else the pinned copy of the last verified publication.

    The public page is the same verified snapshot (the GP app serves its last
    published copy when its own read fails), so a REST outage no longer leaves
    new Brief articles without GP tags. Every copy must hold at least
    ``GP_DIRECTORY_MIN_CARDS`` cards; a short copy falls through to the next.
    """
    try:
        return require_full_gp_directory(_fetch_gp_directory_rest(timeout), "rest")
    except Exception as rest_error:  # noqa: BLE001 - fall back to the public page
        if isinstance(rest_error, LookupError) and str(rest_error) == "no_credentials":
            raise  # Local and test builds stay offline.
        try:
            return require_full_gp_directory(fetch_public_gp_directory_html(timeout), "public")
        except Exception:  # noqa: BLE001 - fall back to the pinned publication
            pass
        try:
            html = require_full_gp_directory(pinned_gp_directory_html(), "pinned")
        except Exception:
            raise rest_error from None
        print(f"::warning::Brief GP tags use the pinned directory {pinned_directories()['gp']['snapshot_id']} "
              f"(Supabase and {gp_public_url()} unavailable).", flush=True)
        return html


def public_health_field(base_url: str, field_name: str, service: str, timeout: int = 30) -> str:
    """``field_name`` of a static site's own ``/health.json`` when that health
    belongs to ``service`` (``scripts/export_static_site.py`` writes
    ``{"service": "gp", "runtime": "static", "snapshot_id": ...}`` and
    ``{"service": "lp", ..., "run_id": ...}``); empty otherwise."""
    request = Request(base_url.rstrip("/") + "/health.json", headers={"User-Agent": "kpef-newsletter-tags/1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            health = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(health, dict) or health.get("service") != service:
        return ""
    return str(health.get(field_name) or "").strip()


def fetch_public_gp_directory_html(timeout: int = 30) -> str:
    """The public GP site's gps.html, only when the site names its GP snapshot.

    The old app sends ``X-GP-Snapshot-Id``; a static site carries
    ``snapshot_id`` in its own ``/health.json``. A page that names no snapshot
    (for example a copy inside another service's site) is not used.
    """
    request = Request(gp_public_url() + "/gps.html", headers={"User-Agent": "kpef-newsletter-tags/1.0"})
    with urlopen(request, timeout=timeout) as response:
        snapshot = response.headers.get("X-GP-Snapshot-Id")
        html = response.read().decode("utf-8")
    if not snapshot and not public_health_field(gp_public_url(), "snapshot_id", "gp", timeout):
        raise LookupError("public_gp_directory_without_snapshot")
    if 'class="gp-card"' not in html:
        raise LookupError("public_gp_directory_without_rows")
    return html


def pinned_directories(path: Path | None = None) -> dict[str, object]:
    payload = json.loads((path or PINNED_DIRECTORIES).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != PINNED_DIRECTORIES_SCHEMA:
        raise LookupError("invalid_pinned_directories")
    return payload


def pinned_gp_directory_html(path: Path | None = None) -> str:
    """The pinned GP directory as ``gp-card`` markup (the GP -> Brief contract)."""
    pin = pinned_directories(path)["gp"]
    if not isinstance(pin, dict) or not pin.get("snapshot_id"):
        raise LookupError("pinned_gp_without_snapshot")
    cards = []
    for name, gp_id, active in pin.get("cards") or []:
        url = f' data-url="gp-{gp_id}.html"' if str(gp_id).isdigit() else ""
        cards.append(f'<article class="gp-card" data-name="{html_escape(str(name))}"{url}'
                     f' data-active="{1 if active else 0}">')
    return "\n".join(cards)


def pinned_lp_directory(path: Path | None = None) -> dict[str, object]:
    """The pinned LP institution directory as a context payload without programs."""
    pin = pinned_directories(path)["lp"]
    if not isinstance(pin, dict) or not pin.get("run_id"):
        raise LookupError("pinned_lp_without_run")
    institutions = [{"lpCode": str(code), "lpName": str(name)} for code, name in pin.get("institutions") or []]
    if len(institutions) < LP_DIRECTORY_MIN_ROWS:
        raise LookupError(f"pinned_lp_directory_too_small:{len(institutions)}")
    return {"schemaVersion": LP_CONTEXT_VERSION, "source": LP_DIRECTORY_SOURCE, "programs": [],
            "institutions": institutions}


def _fetch_gp_directory_rest(timeout: int = 30) -> str:
    base_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_PUBLISHABLE_KEY") or os.environ.get("SUPABASE_ANON_KEY")
    if not base_url or not key:
        raise LookupError("no_credentials")
    headers = {"apikey": key, "Authorization": f"Bearer {key}", "Accept": "application/json"}

    def get(path: str) -> object:
        with urlopen(Request(f"{base_url}/rest/v1/{path}", headers=headers), timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    snapshots = get("gp_public_snapshots?select=snapshot_id&status=eq.published&order=published_at.desc&limit=1")
    if not isinstance(snapshots, list) or not snapshots or not snapshots[0].get("snapshot_id"):
        raise LookupError("no_published_gp_snapshot")
    snapshot_id = quote(str(snapshots[0]["snapshot_id"]), safe="")
    pages = get(f"gp_public_pages?select=page_html&snapshot_id=eq.{snapshot_id}&page_path=eq.gps.html&limit=1")
    if not isinstance(pages, list) or not pages or not pages[0].get("page_html"):
        raise LookupError("no_gp_directory_page")
    return str(pages[0]["page_html"])


# --- LP public context (LP -> Brief links) ---------------------------------

LP_CONTEXT_VERSION = "lp-public-notice-context-v1"

PINNED_DIRECTORIES = REPO_ROOT / "services" / "newsletter" / "data" / "published_directories.json"
PINNED_DIRECTORIES_SCHEMA = "kpef-brief-published-directories-v1"


def public_base_url(name: str, default: str) -> str:
    return (os.environ.get(name) or default).rstrip("/")


def gp_public_url() -> str:
    return public_base_url("GP_PUBLIC_URL", "https://kpef-gp.vercel.app")


def lp_public_url() -> str:
    return public_base_url("LP_PUBLIC_URL", "https://kpef-lp.vercel.app")


def fetch_lp_public_context(timeout: int = 30) -> dict[str, object]:
    """The published LP context (``lp_public_notice_context()``), read-only."""
    base_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_PUBLISHABLE_KEY") or os.environ.get("SUPABASE_ANON_KEY")
    if not base_url or not key:
        raise LookupError("no_credentials")
    request = Request(
        f"{base_url}/rest/v1/rpc/lp_public_notice_context",
        data=b"{}",
        headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "Accept": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("schemaVersion") != LP_CONTEXT_VERSION:
        raise LookupError("invalid_lp_context")
    return payload


# The published directory lists 22 institutions (2026-12-21) and only grows as
# official notices are added. Fewer rows than this means a broken page, so LP
# links stay as they were in the previous archive.
LP_DIRECTORY_MIN_ROWS = 15
LP_DIRECTORY_SOURCE = "public-directory"
LP_DIRECTORY_ROW_RE = re.compile(
    r'<td class="inst-name"><a href="institution-([a-z0-9_-]+)[.]html">.*?<b>([^<]+)</b>', re.DOTALL)


def parse_lp_directory(page_html: str) -> dict[str, object]:
    """The public LP directory as a context payload that has pages but no programs."""
    names: dict[str, str] = {}
    for code, name in LP_DIRECTORY_ROW_RE.findall(page_html or ""):
        names.setdefault(code, " ".join(unescape(name).split()))
    if len(names) < LP_DIRECTORY_MIN_ROWS:
        raise LookupError(f"lp_directory_too_small:{len(names)}")
    return {
        "schemaVersion": LP_CONTEXT_VERSION,
        "source": LP_DIRECTORY_SOURCE,
        "programs": [],
        "institutions": [{"lpCode": code, "lpName": name} for code, name in names.items()],
    }


def fetch_public_lp_directory(base_url: str | None = None, timeout: int = 30) -> dict[str, object]:
    url = (base_url or lp_public_url()).rstrip("/") + "/institution-directory.html"
    with urlopen(Request(url, headers={"User-Agent": "kpef-newsletter-tags/1.0"}), timeout=timeout) as response:
        run = response.headers.get("X-LP-Run")
        html = response.read().decode("utf-8")
    if not run and not public_health_field(base_url or lp_public_url(), "run_id", "lp", timeout):
        raise LookupError("public_lp_directory_without_run")
    return parse_lp_directory(html)


def fetch_lp_link_context(timeout: int = 30) -> dict[str, object]:
    """The published LP context, else the institution pages of the public LP
    site, else those of the pinned last verified publication."""
    try:
        return fetch_lp_public_context(timeout)
    except Exception as rest_error:  # noqa: BLE001 - fall back to the public page
        if isinstance(rest_error, LookupError) and str(rest_error) == "no_credentials":
            raise  # Local and test builds stay offline.
        try:
            return fetch_public_lp_directory(timeout=timeout)
        except Exception:  # noqa: BLE001 - fall back to the pinned publication
            pass
        try:
            payload = pinned_lp_directory()
        except Exception:
            raise rest_error from None
        print(f"::warning::Brief LP links use the pinned directory {pinned_directories()['lp']['run_id']} "
              f"(Supabase and {lp_public_url()} unavailable).", flush=True)
        return payload


# Stage families an article and an official program stage can share.
STAGE_RECRUITMENT = "recruitment"
STAGE_SHORTLIST = "shortlist"
STAGE_SELECTION = "selection"
STAGE_LABELS = {STAGE_RECRUITMENT: "모집 공고", STAGE_SHORTLIST: "중간 심사", STAGE_SELECTION: "선정 결과"}


@dataclass(frozen=True)
class ProgramRef:
    program_id: str
    lp_code: str
    name: str
    url: str
    year: str
    credit: bool
    mixed: bool
    stages: tuple[tuple[str, str], ...]  # (stage family, YYYY-MM-DD)
    selected_keys: frozenset[str] = frozenset()


@dataclass
class LpLinkContext:
    pages: dict[str, str] = field(default_factory=dict)  # institution code -> page URL
    programs: list[ProgramRef] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # institution code -> name on the LP page
    programs_known: bool = True  # False when only institution pages could be read


_ID_RE = re.compile(r"[a-z0-9_-]+")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_YEAR_RE = re.compile(r"(20\d{2})\s*년")


def _program_year(*texts: str) -> str:
    for text in texts:
        match = _YEAR_RE.search(str(text or ""))
        if match:
            return match.group(1)
    return ""


def parse_lp_context(payload: dict[str, object], base_url: str | None = None) -> LpLinkContext:
    """Institution pages and program stages from the published LP context.

    ``programs`` (all published programs) is preferred. A context published
    before that field existed still lists official selections in ``notices``:
    those give the recruitment and result dates of selected programs only.
    """
    base = (base_url or lp_public_url()).rstrip("/")
    context = LpLinkContext(programs_known=payload.get("source") != LP_DIRECTORY_SOURCE)
    rows = payload.get("programs") if isinstance(payload.get("programs"), list) else None
    from_notices = rows is None
    if from_notices:
        rows = payload.get("notices") if isinstance(payload.get("notices"), list) else []
    seen: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        program_id = str(row.get("id") or row.get("noticeId") or "").strip()
        code = str(row.get("lpCode") or "").strip()
        if not _ID_RE.fullmatch(program_id) or not _ID_RE.fullmatch(code) or program_id in seen:
            continue
        seen.add(program_id)
        context.pages.setdefault(code, f"{base}/institution-{code}.html")
        if from_notices:
            stages = [(STAGE_RECRUITMENT, str(row.get("announcedDate") or "")),
                      (STAGE_SELECTION, str(row.get("eventDate") or ""))]
        else:
            stages = [(str(item.get("stage") or ""), str(item.get("date") or ""))
                      for item in row.get("stages") or [] if isinstance(item, dict)]
        stages = [(stage, day[:10]) for stage, day in stages
                  if stage in STAGE_LABELS and _DATE_RE.fullmatch(day[:10])]
        title = str(row.get("title") or "")
        name = " ".join(str(row.get("programName") or title).split())
        scope = str(row.get("assetScope") or row.get("assetClass") or "")
        if not stages or not name:
            continue
        context.programs.append(ProgramRef(
            program_id=program_id,
            lp_code=code,
            name=name,
            url=f"{base}/program-{program_id}.html",
            year=str(row.get("year") or "") or _program_year(title, name) or min(day for _, day in stages)[:4],
            credit=scope == "크레딧" or bool(re.search(r"크레딧|credit|인수금융|대출", f"{title} {name}", re.IGNORECASE)),
            mixed=scope == "PE·VC",
            stages=tuple(stages),
            selected_keys=frozenset(compact_key(n) for n in row.get("selectedGpNames") or [] if compact_key(str(n))),
        ))
    for row in payload.get("institutions") or []:
        code = str(row.get("lpCode") or "").strip() if isinstance(row, dict) else ""
        if _ID_RE.fullmatch(code):
            context.pages.setdefault(code, f"{base}/institution-{code}.html")
            if row.get("lpName"):
                context.names[code] = str(row["lpName"])
    return context


def drop_renamed_pages(context: LpLinkContext, lp_aliases: Iterable["EntityAlias"]) -> None:
    """A page whose LP-side name is not our name for that code is not linked."""
    ours = {alias.ref.removeprefix("lp:"): compact_key(alias.name) for alias in lp_aliases}
    for code, name in context.names.items():
        if code in ours and ours[code] != compact_key(name):
            context.pages.pop(code, None)


# Article wording for a program stage. Recruitment words alone are common in
# policy news, so every stage also needs a mandate word (PROGRAM_WORD_RE).
PROGRAM_WORD_RE = re.compile(
    r"위탁\s*운용사|운용사\s*선정|GP\s*선정|출자\s*사업|출자\s*공고|블라인드\s*펀드|콘테스트|숏리스트|우선\s*협상"
    r"|(?:정시|수시)\s*출자|위탁\s*운용",
    re.IGNORECASE,
)
SHORTLIST_WORD_RE = re.compile(r"숏리스트|1차\s*(?:심사|관문|통과)|우선\s*협상|압축|PT\s*대상|현장\s*실사|서류\s*심사")
SELECTION_WORD_RE = re.compile(
    r"최종\s*선정|선정\s*(?:결과|완료)|선정(?:했|됐|되었|하였)|선정$|낙점|뽑았|뽑혔|품었|따냈|확정"
    r"|(?:곳|개사|개\s*운용사|운용사)\s*(?:을|를)?\s*선정"
)
SELECTION_PLAN_RE = re.compile(r"선정\s*(?:계획|공고|절차|착수|예정|일정|나선|나섰|추진)")
RECRUITMENT_WORD_RE = re.compile(r"모집|공고|접수|출자\s*사업\s*(?:착수|시작|개시)|선정\s*(?:계획|절차|착수|나선|나섰)")
CREDIT_WORD_RE = re.compile(r"크레딧|credit|사모\s*대출|인수\s*금융|메자닌|대출\s*펀드", re.IGNORECASE)
VC_ONLY_WORD_RE = re.compile(r"벤처|(?<![A-Za-z])VC(?![A-Za-z])")
PE_WORD_RE = re.compile(r"(?<![A-Za-z])PEF?(?![A-Za-z])|사모|블라인드|바이아웃|프라이빗\s*에[쿼퀴]티", re.IGNORECASE)
# The article appears within this many days after the official stage, or a
# couple of days before it when the press reports a result the day earlier.
STAGE_WINDOW_AFTER = 21
STAGE_WINDOW_BEFORE = 2


def article_stage(text: str) -> str:
    if not PROGRAM_WORD_RE.search(text):
        return ""
    if SHORTLIST_WORD_RE.search(text):
        return STAGE_SHORTLIST
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if any(SELECTION_WORD_RE.search(line) and not SELECTION_PLAN_RE.search(line) for line in lines):
        return STAGE_SELECTION
    if RECRUITMENT_WORD_RE.search(text):
        return STAGE_RECRUITMENT
    return ""


# Words nearly every official program shares; a name made only of these
# ("2026 블라인드 PEF", "2024년 국내 사모투자") cannot be told apart in the news.
GENERIC_PROGRAM_WORD_RE = re.compile(
    r"블라인드|메인|펀드|벤처|사모|대체|투자|국내|상품|위탁|운용사|선정|공고|계획|모집|출자|사업|정기|정시|수시|시행|일반|지원|전략|분야|전용"
    r"|소형|중형|대형|주관|재공고|상반기|하반기|중앙회|노란우산|공제회?|산업은행|캠코|간접|매칭|ibk|kdb|pef?|vc|20\d{2}|\d{2}년|년도|년|\d+(?:차|호|월)|형|및|자|재",
    re.IGNORECASE,
)
PROGRAM_ROUND_RE = re.compile(r"(\d+)\s*(차|호)(?!\s*(?:심사|관문|통과|클로징|마감|결성))|(상|하)반기")


def program_name_words(name: str) -> list[str]:
    """The words of an official name that tell this program from the others."""
    words = [compact_key(word) for word in re.split(r"[\s·ㆍ∙,()\[\]【】/]+", name or "")]
    return [word for word in dict.fromkeys(words) if len(GENERIC_PROGRAM_WORD_RE.sub("", word)) >= 2]


def names_program(text: str, name: str) -> bool:
    """The article states every identifying word, and no other round or half-year."""
    words = program_name_words(name)
    key = compact_key(text)
    if not words or not all(word in key for word in words):
        return False
    written: dict[str, set[str]] = {}
    for number, unit, half in PROGRAM_ROUND_RE.findall(text):
        written.setdefault(unit or "반기", set()).add(number or half)
    return all(not written.get(unit or "반기") or (number or half) in written[unit or "반기"]
               for number, unit, half in PROGRAM_ROUND_RE.findall(name))


def match_program(
    text: str,
    report_date: str,
    lp_codes: list[str],
    gp_names: list[str],
    context: LpLinkContext | None,
) -> ProgramRef | None:
    """The one official program stage an article reports, or None.

    Needs one linked LP, the words that identify the program's official name
    (a generic name never links), a stage the wording states, an official stage of that
    family dated close to the article, a matching year when one is written,
    consistent credit/VC scope and, for results, no selected-manager conflict.
    Two or more candidates mean no link: the Brief never guesses.
    """
    if context is None or len(lp_codes) != 1 or not _DATE_RE.fullmatch(str(report_date or "")[:10]):
        return None
    stage = article_stage(text)
    if not stage:
        return None
    day = date.fromisoformat(str(report_date)[:10])
    years = set(_YEAR_RE.findall(text))
    credit = bool(CREDIT_WORD_RE.search(text))
    vc_only = bool(VC_ONLY_WORD_RE.search(text)) and not PE_WORD_RE.search(text)
    gp_keys = {compact_key(name) for name in gp_names if compact_key(name)}
    candidates: list[ProgramRef] = []
    for program in context.programs:
        if program.lp_code != lp_codes[0]:
            continue
        if years and program.year not in years:
            continue
        if not names_program(text, program.name):
            continue
        if credit != program.credit or (vc_only and not program.mixed):
            continue
        if not any(
            family == stage
            and date.fromisoformat(stage_day) - timedelta(days=STAGE_WINDOW_BEFORE)
            <= day
            <= date.fromisoformat(stage_day) + timedelta(days=STAGE_WINDOW_AFTER)
            for family, stage_day in program.stages
        ):
            continue
        if stage == STAGE_SELECTION and gp_keys and program.selected_keys and not gp_keys & program.selected_keys:
            continue
        candidates.append(program)
    return candidates[0] if len(candidates) == 1 else None


# --- Matching --------------------------------------------------------------

HANGUL = "가-힣"
# A short alias may be followed by a particle (캠코는, 산은이) but not by more of a word (산은캐피탈).
PARTICLE_START = "은는이가을를의과와도에로측등만"
# Names that are often not acting as a private equity manager in the news.
GP_CONTEXT_GATED_NAME_RE = re.compile(
    r"(증권|은행|자산운용|투자운용|금융투자|생명|화재|보험|공사|공단|에너지|상사|카운티|플랫폼|홀딩스)$"
)
# For a gated name the PE word must sit next to it (NH투자증권 PE본부), not just
# anywhere in the article (KB자산운용이 ... 위탁운용사(GP) 선정 출자).
GATED_CONTEXT_BEFORE = 12
GATED_CONTEXT_AFTER = 16
PE_CONTEXT_RE = re.compile(
    r"(?<![A-Za-z])(?:PEF?|GP)(?![A-Za-z])|사모|블라인드|바이아웃|위탁\s*운용|프라이빗\s*에[쿼퀴]티",
    re.IGNORECASE,
)
PRIOR_ROLE_BEFORE_RE = re.compile(r"(?:^|[^가-힣])(?:전|前)\s*$")
# "A·B 출신": A is a former employer too. Only the middle dot joins such a list;
# after a comma A is usually the subject ("MBK, 삼성 출신 영입").
PRIOR_ROLE_AFTER_RE = re.compile(
    r"^(?:\s*[·ㆍ∙]\s*[가-힣A-Za-z0-9&]{2,15}(?:\s?PE)?){0,4}\s*출신|^\s*에서\s*독립"
)
# LP aliases too generic to name one institution.
LP_EXCLUDED_ALIASES = {
    "모태펀드", "국부펀드", "기금운용본부", "서울시 펀드", "콘텐츠펀드", "영화펀드", "스포츠산업펀드",
    "CU", "TP", "HF", "SBA", "KOSAF",
}


def compact_key(value: str) -> str:
    value = re.sub(r"\(주\)|㈜|주식회사|유한회사|유한책임회사|\(유\)", "", value or "")
    return re.sub(r"[^0-9A-Za-z가-힣]", "", value).lower()


def _hangul_count(value: str) -> int:
    return len(re.findall(f"[{HANGUL}]", value))


def compile_alias(alias: str) -> re.Pattern[str] | None:
    alias = " ".join((alias or "").split())
    if len(compact_key(alias)) < 2:
        return None
    body = r"\s*".join(re.escape(part) for part in alias.split(" "))
    first, last = alias[0], alias[-1]
    left = r"(?<![A-Za-z0-9])" if first.isascii() and first.isalnum() else f"(?<![{HANGUL}])"
    strict_right = (last.isascii() and last.isalnum()) or (not re.search(r"[A-Za-z0-9]", alias) and _hangul_count(alias) <= 3)
    if strict_right:
        right = rf"(?![A-Za-z0-9])(?=$|[^{HANGUL}]|[{PARTICLE_START}])"
    else:
        right = ""
    return re.compile(left + body + right, re.IGNORECASE)


@dataclass(frozen=True)
class EntityAlias:
    kind: str  # "GP" or "LP"
    ref: str
    name: str
    alias: str
    pattern: re.Pattern[str]
    needs_pe_context: bool = False


@dataclass
class TagCatalog:
    aliases: list[EntityAlias] = field(default_factory=list)
    status: dict[str, str] = field(default_factory=dict)
    lp_context: LpLinkContext | None = None

    def available(self, kind: str) -> bool:
        return self.status.get(kind, "").startswith("ok")


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(handle)]


def _add(target: list[EntityAlias], seen: set[tuple[str, str]], kind: str, ref: str, name: str, alias: str,
         needs_pe_context: bool = False) -> None:
    key = (ref, compact_key(alias))
    if key in seen:
        return
    pattern = compile_alias(alias)
    if pattern is None:
        return
    seen.add(key)
    target.append(EntityAlias(kind, ref, name, alias, pattern, needs_pe_context))


def load_lp_aliases(institutions: Path = LP_INSTITUTIONS_CSV, overrides: Path = LP_ALIAS_OVERRIDES) -> list[EntityAlias]:
    rows = _read_csv(institutions)
    names = {row["lp_code"]: row["lp_name"] for row in rows if row.get("lp_code") and row.get("lp_name")}
    alias_owners: dict[str, set[str]] = {}
    candidates: list[tuple[str, str]] = []
    for row in rows:
        code = row.get("lp_code", "")
        if code not in names:
            continue
        for alias in [row["lp_name"], *row.get("aliases", "").split(";")]:
            alias = alias.strip()
            if alias and alias not in LP_EXCLUDED_ALIASES:
                candidates.append((code, alias))
                alias_owners.setdefault(compact_key(alias), set()).add(code)
    for row in _read_csv(overrides):
        code, alias = row.get("lp_code", ""), row.get("alias_name", "")
        if row.get("display_name") and code not in names:
            names[code] = row["display_name"]
        if code in names and alias:
            candidates.append((code, alias))
            alias_owners.setdefault(compact_key(alias), set()).add(code)
    aliases: list[EntityAlias] = []
    seen: set[tuple[str, str]] = set()
    for code, alias in candidates:
        owners = alias_owners.get(compact_key(alias), set())
        # An alias two institutions share names neither, unless it is one's own name.
        if len(owners) > 1 and compact_key(names[code]) != compact_key(alias):
            continue
        _add(aliases, seen, "LP", f"lp:{code}", names[code], alias)
    return aliases


def gp_name_variants(name: str) -> list[str]:
    variants = [name]
    for a, b in (("에쿼티", "에퀴티"), ("에퀴티", "에쿼티")):
        if a in name:
            variants.append(name.replace(a, b))
    for suffix in ("프라이빗에쿼티", "프라이빗에퀴티"):
        if name.endswith(suffix) and len(name) - len(suffix) >= 2:
            variants.append(name[: -len(suffix)] + "PE")
    # 뉴젠인베스트먼트 -> 뉴젠인베 (press shorthand); a one-syllable stem is too vague.
    if name.endswith("인베스트먼트") and len(name) - len("인베스트먼트") >= 2:
        variants.append(name[: -len("인베스트먼트")] + "인베")
    return list(dict.fromkeys(variants))


def load_gp_aliases(page_html: str, overrides: Path = GP_ALIAS_OVERRIDES,
                    lp_names: Iterable[str] = ()) -> list[EntityAlias]:
    """GP aliases; institutions that are LPs are left to the LP tags."""
    lp_keys = {compact_key(name) for name in lp_names}
    directory = [entry for entry in parse_gp_directory(page_html) if compact_key(entry[1]) not in lp_keys]
    # Every card can be the target of a reviewed alias; only active or profiled
    # managers are matched by their own name (dissolved houses without a profile
    # are mostly unrelated companies when their names appear in news).
    by_name = {name: (ref, name) for ref, name, _, _ in directory}
    own_name = [(ref, name) for ref, name, has_profile, active in directory if has_profile or active]
    names = [name for _, name in own_name]
    aliases: list[EntityAlias] = []
    seen: set[tuple[str, str]] = set()

    def add(ref: str, name: str, alias: str) -> None:
        _add(aliases, seen, "GP", ref, name, alias, bool(GP_CONTEXT_GATED_NAME_RE.search(name)))

    for ref, name in own_name:
        for variant in gp_name_variants(name):
            add(ref, name, variant)
    for row in _read_csv(overrides):
        standard, alias = row.get("standard_gp_name", ""), row.get("alias_name", "")
        if not standard or not alias:
            continue
        target = by_name.get(standard)
        if target is None:
            # The directory may use a shorter public name (어펄마캐피탈 for 어펄마캐피탈매니져스코리아).
            prefixed = [n for n in names if len(n) >= 4 and standard.startswith(n)]
            if len(prefixed) == 1:
                target = by_name[prefixed[0]]
        if target is None:
            continue  # reviewed alias of a manager the published directory does not list
        add(target[0], target[1], alias)
        add(target[0], target[1], standard)
    return aliases


def load_catalog(
    fetch_gp_html: Callable[[], str] = fetch_gp_directory_html,
    lp_institutions: Path = LP_INSTITUTIONS_CSV,
    lp_overrides: Path = LP_ALIAS_OVERRIDES,
    gp_overrides: Path = GP_ALIAS_OVERRIDES,
    fetch_lp_context: Callable[[], dict[str, object]] = fetch_lp_link_context,
) -> TagCatalog:
    """Load both sources independently; a failure in one never stops the other."""
    catalog = TagCatalog()
    try:
        catalog.lp_context = parse_lp_context(fetch_lp_context())
        if not catalog.lp_context.pages:
            raise LookupError("empty_lp_context")
        catalog.status["LP_LINKS"] = f"ok:{len(catalog.lp_context.pages)}:{len(catalog.lp_context.programs)}"
        catalog.status["LP_PROGRAMS"] = "ok" if catalog.lp_context.programs_known else "unavailable:public_directory"
    except Exception as exc:  # noqa: BLE001 - links are optional
        reason = str(exc) if isinstance(exc, LookupError) else type(exc).__name__
        catalog.status["LP_LINKS"] = catalog.status["LP_PROGRAMS"] = f"unavailable:{reason}"
        catalog.lp_context = None
    lp_aliases: list[EntityAlias] = []
    try:
        lp_aliases = load_lp_aliases(lp_institutions, lp_overrides)
        catalog.status["LP"] = f"ok:{len({a.ref for a in lp_aliases})}"
        if catalog.lp_context:
            drop_renamed_pages(catalog.lp_context, lp_aliases)
    except Exception as exc:  # noqa: BLE001 - tags are optional
        catalog.status["LP"] = f"unavailable:{type(exc).__name__}"
    gp_aliases: list[EntityAlias] = []
    try:
        gp_aliases = load_gp_aliases(fetch_gp_html(), gp_overrides, {a.name for a in lp_aliases} | {a.alias for a in lp_aliases})
        if not gp_aliases:
            raise LookupError("empty_gp_directory")
        catalog.status["GP"] = f"ok:{len({a.ref for a in gp_aliases})}"
    except Exception as exc:  # noqa: BLE001 - tags are optional
        reason = str(exc) if isinstance(exc, LookupError) else type(exc).__name__
        catalog.status["GP"] = f"unavailable:{reason}"
        gp_aliases = []
    catalog.aliases = lp_aliases + gp_aliases
    return catalog


def _has_pe_context_near(text: str, start: int, end: int) -> bool:
    window = text[max(0, start - GATED_CONTEXT_BEFORE):end + GATED_CONTEXT_AFTER]
    return bool(PE_CONTEXT_RE.search(window.replace(text[start:end], " ")))


def _is_prior_role(text: str, start: int, end: int) -> bool:
    return bool(PRIOR_ROLE_BEFORE_RE.search(text[max(0, start - 3):start]) or PRIOR_ROLE_AFTER_RE.search(text[end:end + 80]))


def tag_text(title: str, summary: str, catalog: TagCatalog, report_date: str = "") -> dict[str, list]:
    """GP and LP names an article is about, in order of first mention, and the
    profile/program links of the names whose identity is unique."""
    text = f"{title or ''}\n{summary or ''}"
    hits: list[tuple[int, int, EntityAlias]] = []
    for alias in catalog.aliases:
        for match in alias.pattern.finditer(text):
            if _is_prior_role(text, match.start(), match.end()):
                continue
            if alias.needs_pe_context and not _has_pe_context_near(text, match.start(), match.end()):
                continue
            hits.append((match.start(), match.end(), alias))
            break
    # A shorter match inside another entity's longer match is part of that name.
    kept = [
        (start, end, alias)
        for start, end, alias in hits
        if not any(
            other.ref != alias.ref and o_start <= start and end <= o_end and (o_end - o_start) > (end - start)
            for o_start, o_end, other in hits
        )
    ]
    # One span read as two different entities of a kind is ambiguous: no link.
    ambiguous = {
        alias.ref
        for start, end, alias in kept
        for o_start, o_end, other in kept
        if other.ref != alias.ref and other.kind == alias.kind and (o_start, o_end) == (start, end)
    }
    first_seen: dict[str, tuple[int, EntityAlias]] = {}
    for start, _, alias in kept:
        if alias.ref not in first_seen or start < first_seen[alias.ref][0]:
            first_seen[alias.ref] = (start, alias)
    ordered = sorted(first_seen.values(), key=lambda item: item[0])
    lp_names = list(dict.fromkeys(a.name for _, a in ordered if a.kind == "LP"))[:MAX_LP_TAGS]
    lp_keys = {compact_key(name) for name in lp_names}
    gp_names = [name for name in dict.fromkeys(a.name for _, a in ordered if a.kind == "GP") if compact_key(name) not in lp_keys]
    gp_names = gp_names[:MAX_GP_TAGS]
    refs_by_name: dict[tuple[str, str], set[str]] = {}
    for _, alias in ordered:
        refs_by_name.setdefault((alias.kind, alias.name), set()).add(alias.ref)

    def unique_ref(kind: str, name: str, prefix: str) -> str:
        refs = refs_by_name.get((kind, name), set())
        if len(refs) != 1:
            return ""
        ref = next(iter(refs))
        return ref.removeprefix(prefix) if ref.startswith(prefix) and ref not in ambiguous else ""

    gp_links = []
    for name in gp_names:
        gp_id = unique_ref("GP", name, "gp:")
        if gp_id.isdigit():
            gp_links.append({"id": gp_id, "name": name, "url": f"{gp_public_url()}/gp-{gp_id}.html"})
    lp_links = []
    pages = catalog.lp_context.pages if catalog.lp_context else {}
    for name in lp_names:
        code = unique_ref("LP", name, "lp:")
        if code and code in pages:
            lp_links.append({"code": code, "name": name, "url": pages[code]})
    program_links = []
    # A program link needs every LP named in the article resolved to one page.
    if len(lp_links) == len(lp_names):
        program = match_program(text, report_date, [link["code"] for link in lp_links], gp_names, catalog.lp_context)
        if program is not None:
            stage = article_stage(text)
            program_links.append({
                "id": program.program_id,
                "code": program.lp_code,
                "name": program.name,
                "stage": STAGE_LABELS[stage],
                "url": program.url,
            })
    return {
        "gpNames": gp_names,
        "lpNames": lp_names,
        "gpProfileLinks": gp_links,
        "lpProfileLinks": lp_links,
        "programLinks": program_links,
    }


def _article_summary(article: dict[str, object]) -> str:
    summary = str(article.get("summaryText") or "")
    lines = article.get("summaryLines")
    if isinstance(lines, list):
        summary = " ".join([summary, *[str(line) for line in lines]])
    return summary


LINK_FIELDS = ("gpNames", "lpNames", "gpProfileLinks", "lpProfileLinks", "programLinks")


def _list_field(article: dict[str, object], key: str) -> list:
    values = article.get(key) or []
    if not isinstance(values, list):
        return []
    if key.endswith("Links"):
        return [dict(item) for item in values if isinstance(item, dict) and item.get("name") and item.get("url")]
    return [str(item) for item in values if item]


def _url_key(article: dict[str, object]) -> str:
    return str(article.get("url") or article.get("sourceUrl") or "").strip()


def tag_archive_entries(
    entries: list[dict[str, object]],
    catalog: TagCatalog,
    previous_entries: Iterable[dict[str, object]] = (),
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Return re-tagged copies of archive entries and a small report.

    For a kind whose source is unavailable, each article keeps that kind's tags
    from ``previous_entries`` (or its own), so an outage never wipes tags.
    """
    previous: dict[str, dict[str, list]] = {}
    for entry in previous_entries:
        for article in entry.get("articles", []) if isinstance(entry, dict) else []:
            if isinstance(article, dict) and _url_key(article):
                previous[_url_key(article)] = {key: _list_field(article, key) for key in LINK_FIELDS}
    # Source of each field: a kind keeps last good values while its source is down.
    fields = {
        "gpNames": ("GP",),
        "lpNames": ("LP",),
        "gpProfileLinks": ("GP",),
        "lpProfileLinks": ("LP", "LP_LINKS"),
        "programLinks": ("LP", "LP_PROGRAMS"),
    }
    counts = {"articles": 0, "with_gp": 0, "with_lp": 0, "gp_links": 0, "lp_links": 0, "program_links": 0}
    tagged_entries: list[dict[str, object]] = []
    for entry in entries:
        next_entry = dict(entry)
        articles = []
        for article in entry.get("articles", []) or []:
            if not isinstance(article, dict):
                continue
            next_article = dict(article)
            report_date = str(entry.get("reportDate") or "")
            tags = tag_text(str(article.get("title") or ""), _article_summary(article), catalog, report_date)
            kept = previous.get(_url_key(article), {})
            for key, kinds in fields.items():
                if all(catalog.available(kind) for kind in kinds):
                    next_article[key] = tags[key]
                else:
                    next_article[key] = kept.get(key) or _list_field(article, key)
            counts["articles"] += 1
            counts["with_gp"] += bool(next_article["gpNames"])
            counts["with_lp"] += bool(next_article["lpNames"])
            counts["gp_links"] += len(next_article["gpProfileLinks"])
            counts["lp_links"] += len(next_article["lpProfileLinks"])
            counts["program_links"] += len(next_article["programLinks"])
            articles.append(next_article)
        next_entry["articles"] = articles
        tagged_entries.append(next_entry)
    return tagged_entries, {"status": dict(catalog.status), **counts}


_CATALOG: TagCatalog | None = None


def default_catalog() -> TagCatalog:
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = load_catalog()
    return _CATALOG


def apply_display_tags(
    entries: list[dict[str, object]],
    previous_entries: Iterable[dict[str, object]] = (),
    catalog: TagCatalog | None = None,
) -> list[dict[str, object]]:
    """Archive entries with GP·LP display tags; the input unchanged on any error."""
    try:
        tagged, report = tag_archive_entries(entries, catalog or default_catalog(), previous_entries)
    except Exception as exc:  # noqa: BLE001 - the Brief must publish without tags
        print(f"::warning::Brief GP/LP tags skipped: {type(exc).__name__}", flush=True)
        return entries
    status = report["status"]
    print(
        "brief_entity_tags "
        + " ".join(f"{kind.lower()}={status.get(kind, '')}" for kind in ("GP", "LP", "LP_LINKS", "LP_PROGRAMS"))
        + f" articles={report['articles']} with_gp={report['with_gp']} with_lp={report['with_lp']}"
        + f" gp_links={report['gp_links']} lp_links={report['lp_links']} program_links={report['program_links']}",
        flush=True,
    )
    for kind in ("GP", "LP", "LP_LINKS", "LP_PROGRAMS"):
        if not str(status.get(kind, "")).startswith("ok"):
            label = {"LP_LINKS": "LP profile links", "LP_PROGRAMS": "LP program links"}.get(kind, f"{kind} tags")
            print(f"::warning::Brief {label} kept from the previous archive ({status.get(kind)}).", flush=True)
    return tagged
