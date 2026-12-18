"""FSS fund directory (funds.html) packaged beside a verified GP snapshot.

Used while the GP publication cannot write a new snapshot (E-3, Supabase REST
402). The supplement never changes a page of the verified snapshot. It is
served only when it names that exact snapshot and was built from the same
versioned FSS source file (``source_sha256``) and reporting period, and every
GP profile link inside it points to a page of that snapshot. When a later
snapshot carries its own funds.html, that page wins and this file stops
matching.

The only change to snapshot pages is the FUND entry tab, added at response
time to the GP section tabs of pages from the matching snapshot.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
from pathlib import Path
from threading import RLock

SCHEMA = "kpef-gp-fund-supplement-v1"
PAGE_NAME = "funds.html"
DEFAULT_PATH = Path(__file__).resolve().parent / "last_good" / "gp-fund-supplement.json.gz"
_REQUIRED_MARKUP = ('id="fundSearch"', 'id="fundYear"', 'id="fundState"', 'id="fundSort"', 'id="fundList"')
_PROFILE_HREF_RE = re.compile(r'href="((?:gp|person)-[0-9]+\.html)"')
_GP_TABS_RE = re.compile(r'(<nav class="brief-section-tabs gp-section-tabs"[^>]*>)(.*?)(</nav>)', re.DOTALL)
_FUND_TAB = '\n        <a class="brief-section-tab" href="/funds.html">{label}</a>\n      '
_CACHE: dict[str, object] = {"key": None, "supplement": None}
_LOCK = RLock()


class GPFundSupplementError(ValueError):
    pass


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify_supplement(supplement: object, base: dict | None) -> dict:
    """Check the supplement against the verified snapshot it accompanies."""
    if not isinstance(supplement, dict) or supplement.get("schema") != SCHEMA or supplement.get("service") != "gp":
        raise GPFundSupplementError("Unsupported GP fund supplement")
    if not isinstance(base, dict) or not base.get("snapshot_id"):
        raise GPFundSupplementError("No verified GP snapshot to accompany")
    for key in ("snapshot_id", "source_sha256", "reporting_period", "content_sha256"):
        if not supplement.get("base_" + key) or supplement.get("base_" + key) != base.get(key):
            raise GPFundSupplementError(f"GP fund supplement does not match the snapshot {key}")
    if PAGE_NAME in base.get("pages", {}):
        raise GPFundSupplementError("The snapshot already has its own fund directory")
    page = supplement.get("page")
    html = page.get("html") if isinstance(page, dict) else None
    if not isinstance(html, str) or not html or _sha256(html) != page.get("sha256"):
        raise GPFundSupplementError("GP fund supplement page hash mismatch")
    if "<!doctype html>" not in html.lower() or any(markup not in html for markup in _REQUIRED_MARKUP):
        raise GPFundSupplementError("GP fund supplement page is incomplete")
    if str(base["reporting_period"]) not in html:
        raise GPFundSupplementError("GP fund supplement does not show the snapshot period")
    missing = sorted({href for href in _PROFILE_HREF_RE.findall(html)} - set(base.get("pages", {})))
    if missing:
        raise GPFundSupplementError(f"GP fund supplement links to pages outside the snapshot: {missing[:3]}")
    return supplement


def read_supplement(path: Path, base: dict | None) -> dict:
    with gzip.open(path, "rb") as handle:
        return verify_supplement(json.loads(handle.read().decode("utf-8")), base)


def supplement_path() -> Path:
    return Path(os.environ.get("GP_FUND_SUPPLEMENT_PATH") or DEFAULT_PATH)


def load_supplement(base: dict | None) -> dict | None:
    """The packaged supplement for ``base``, or None when absent or not matching."""
    if not base:
        return None
    path = supplement_path()
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size, base.get("snapshot_id"), base.get("content_sha256"))
    with _LOCK:
        if _CACHE["key"] != key:
            try:
                supplement = read_supplement(path, base)
            except (OSError, ValueError, UnicodeDecodeError, AttributeError, TypeError):
                supplement = None
            _CACHE.update(key=key, supplement=supplement)
        return _CACHE["supplement"]


def add_fund_tab(page_html: str) -> str:
    """Append the fund tab to the GP section tabs once; other markup is unchanged.

    The label follows the snapshot's own tabs: 펀드 next to 시장/운용사, FUND next to
    the older MARKET/GP pages, so a page never mixes the two.
    """
    match = _GP_TABS_RE.search(page_html)
    # Called on served HTML, after rewrite_gp_navigation made links root-relative.
    tabs_html = match.group(2) if match else ""
    if not match or not re.search(r'href="/?gps\.html"', tabs_html) or ">FUND<" in tabs_html or ">펀드<" in tabs_html:
        return page_html
    label = "FUND" if ">MARKET<" in tabs_html else "펀드"
    tabs = tabs_html.rstrip() + _FUND_TAB.format(label=label)
    return page_html[: match.start(2)] + tabs + page_html[match.end(2):]


def describe(supplement: dict | None) -> dict | None:
    if not supplement:
        return None
    keys = ("base_snapshot_id", "built_at", "fund_count", "active_fund_count", "profile_link_count")
    return {key: supplement.get(key) for key in keys} | {"sha256": supplement["page"]["sha256"]}


def write_supplement(supplement: dict, base: dict, path: Path) -> None:
    verify_supplement(supplement, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        with gzip.GzipFile(filename=str(temporary), mode="wb", mtime=0) as handle:
            handle.write(json.dumps(supplement, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        read_supplement(temporary, base)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
