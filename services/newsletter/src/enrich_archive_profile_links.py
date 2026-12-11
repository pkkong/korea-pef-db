#!/usr/bin/env python3
"""Add GP profile links to the published Brief archive, changing nothing else.

Reads only public data: the checked-out GitHub Pages mirror and the published
GP directory (``gps.html`` from the GP service). Each article keeps every
existing field; the only change is a ``gpProfileLinks`` list for GP names the
article already shows in ``gpNames`` and that resolve to exactly one GP
profile page (same matcher as the Brief build). Articles that already carry
links are left as they are. Nothing is collected and no database is touched.

The run stops before writing unless the mirror's embedded archives equal
``archive.json``, every other field is byte-for-byte equal after the change,
and every link points to a profile page listed in the GP directory. With
``--apply`` it writes ``archive.json``, ``index.html`` and ``daily-news.html``
the same way as the late-article backfill.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.newsletter.src import newsletter_entity_tags as tags  # noqa: E402
from services.newsletter.src.newsletter_site_support import ARCHIVE_SCRIPT_RE, read_embedded_archive  # noqa: E402

ARCHIVE_HTML_FILES = ("index.html", "daily-news.html")
FIELD = "gpProfileLinks"
_PROFILE_URL_RE = re.compile(r"https://[^/]+/(gp-[0-9]+\.html)")


class EnrichmentError(RuntimeError):
    pass


def fetch_gp_directory(base_url: str, timeout: int = 30) -> tuple[str, str]:
    request = Request(base_url.rstrip("/") + "/gps.html", headers={"User-Agent": "kpef-newsletter-archive-links/1.0"})
    with urlopen(request, timeout=timeout) as response:
        snapshot_id = response.headers.get("X-GP-Snapshot-Id", "")
        html = response.read().decode("utf-8")
    if not snapshot_id or 'class="gp-card"' not in html:
        raise EnrichmentError("GP directory is not a published snapshot page")
    return html, snapshot_id


def _no_lp_context() -> dict[str, object]:
    raise LookupError("not_used")  # LP links are out of scope for this repair


def enrich(archive: list[dict], gp_html: str, gp_base_url: str) -> tuple[list[dict], dict[str, object]]:
    catalog = tags.load_catalog(fetch_gp_html=lambda: gp_html, fetch_lp_context=_no_lp_context)
    if not catalog.available("GP"):
        raise EnrichmentError(f"GP catalog unavailable: {catalog.status.get('GP')}")
    tagged, _ = tags.tag_archive_entries(archive, catalog, archive)
    directory_pages = set(re.findall(r'data-url="(gp-[0-9]+\.html)"', gp_html))
    base = gp_base_url.rstrip("/") + "/"
    enriched = copy.deepcopy(archive)
    counts = {"articles": 0, "linked_articles": 0, "links": 0, "kept_existing": 0}
    for entry, tagged_entry in zip(enriched, tagged):
        if [a.get("url") for a in entry.get("articles", [])] != [a.get("url") for a in tagged_entry.get("articles", [])]:
            raise EnrichmentError(f"article order changed while tagging {entry.get('reportDate')}")
        for article, candidate in zip(entry.get("articles", []), tagged_entry.get("articles", [])):
            counts["articles"] += 1
            if article.get(FIELD):
                counts["kept_existing"] += 1
                continue
            names = set(article.get("gpNames") or [])
            links = []
            for link in candidate.get(FIELD) or []:
                match = _PROFILE_URL_RE.fullmatch(str(link.get("url", "")))
                if link.get("name") not in names or not match or not str(link["url"]).startswith(base):
                    continue
                if match.group(1) not in directory_pages:
                    raise EnrichmentError(f"link outside the GP directory: {link['url']}")
                links.append({"id": str(link.get("id", "")), "name": link["name"], "url": link["url"]})
            if links:
                article[FIELD] = links
                counts["linked_articles"] += 1
                counts["links"] += len(links)
    check_only_links_added(archive, enriched)
    return enriched, counts


def _without_links(archive: list[dict], keep_existing: list[dict]) -> list[dict]:
    """Undo only fills of an absent or empty link list; anything else stays as written."""
    stripped = copy.deepcopy(archive)
    for entry, original in zip(stripped, keep_existing):
        for article, before in zip(entry.get("articles", []), original.get("articles", [])):
            if FIELD in article and not before.get(FIELD):
                if FIELD in before:
                    article[FIELD] = before[FIELD]
                else:
                    del article[FIELD]
    return stripped


def check_only_links_added(before: list[dict], after: list[dict]) -> None:
    if len(before) != len(after):
        raise EnrichmentError("issue count changed")
    if json.dumps(_without_links(after, before), ensure_ascii=False, sort_keys=True) != json.dumps(
        before, ensure_ascii=False, sort_keys=True
    ):
        raise EnrichmentError("a field other than gpProfileLinks changed")


def check_mirror(site_dir: Path) -> list[dict]:
    archive = json.loads((site_dir / "archive.json").read_text(encoding="utf-8"))
    if not isinstance(archive, list) or not archive:
        raise EnrichmentError("archive.json is empty")
    for name in ARCHIVE_HTML_FILES:
        if read_embedded_archive(site_dir / name) != archive:
            raise EnrichmentError(f"{name} embedded archive differs from archive.json; stop")
    return archive


def write_site(site_dir: Path, archive: list[dict]) -> None:
    (site_dir / "archive.json").write_text(json.dumps(archive, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    payload = json.dumps(archive, ensure_ascii=False).replace("</", "<\\/")
    for name in ARCHIVE_HTML_FILES:
        path = site_dir / name
        html = path.read_text(encoding="utf-8")
        matches = list(ARCHIVE_SCRIPT_RE.finditer(html))
        if len(matches) != 1:
            raise EnrichmentError(f"{name}: expected one embedded archive, found {len(matches)}")
        match = matches[0]
        replaced = f"<script>window.KPEF_DAILY_ARCHIVE = {payload};</script>"
        path.write_text(html[: match.start()] + replaced + html[match.end():], encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-dir", type=Path, required=True, help="checked-out public mirror (gh-pages)")
    parser.add_argument("--gp-url", default=tags.gp_public_url())
    parser.add_argument("--report-out", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    archive = check_mirror(args.site_dir)
    gp_html, snapshot_id = fetch_gp_directory(args.gp_url)
    enriched, counts = enrich(archive, gp_html, args.gp_url)
    distinct = sorted({link["url"] for e in enriched for a in e.get("articles", []) for link in a.get(FIELD) or []})
    summary = {"gp_snapshot_id": snapshot_id, "issues": len(enriched), "distinct_profiles": len(distinct),
               **counts, "applied": bool(args.apply and counts["links"])}
    if args.apply and counts["links"]:
        write_site(args.site_dir, enriched)
        if check_mirror(args.site_dir) != enriched:
            raise EnrichmentError("written mirror does not read back")
    if args.report_out:
        args.report_out.write_text(json.dumps({**summary, "profiles": distinct}, ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8")
    print("archive_profile_links " + " ".join(f"{k}={v}" for k, v in summary.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
