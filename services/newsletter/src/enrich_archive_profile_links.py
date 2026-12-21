#!/usr/bin/env python3
"""Add GP and LP profile links to the published Brief archive, changing nothing else.

Reads only public data: the checked-out GitHub Pages mirror, the published GP
directory (``gps.html`` from the GP service) and the public LP institution
directory (``institution-directory.html`` from the LP service). Each article
keeps every existing field; the only change is a ``gpProfileLinks`` or
``lpProfileLinks`` list for names the article already shows in ``gpNames`` or
``lpNames`` and that resolve to exactly one published page (same matcher as the
Brief build). An LP link only opens that institution's page; it does not say
the institution invested. Articles that already carry links of a kind keep
them. Program links are never added here. If one service cannot be read, the
other kind is still added. Nothing is collected and no database is touched.

The run stops before writing unless the mirror's embedded archives equal
``archive.json``, every other field is byte-for-byte equal after the change,
and every link points to a page listed in that service's directory. With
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
# kind -> (link field, name field, id key, page pattern)
KINDS = {
    "gp": ("gpProfileLinks", "gpNames", "id", re.compile(r"gp-[0-9]+\.html")),
    "lp": ("lpProfileLinks", "lpNames", "code", re.compile(r"institution-[a-z0-9_-]+\.html")),
}
LINK_FIELDS = tuple(kind[0] for kind in KINDS.values())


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


def _unused() -> dict[str, object]:
    raise LookupError("not_used")


def enrich(archive: list[dict], gp_html: str | None, gp_base_url: str,
           lp_directory: dict[str, object] | None = None,
           lp_base_url: str = "") -> tuple[list[dict], dict[str, object]]:
    """``gp_html`` / ``lp_directory`` None means that kind is not requested."""
    catalog = tags.load_catalog(
        fetch_gp_html=(lambda: gp_html) if gp_html is not None else _unused,
        fetch_lp_context=(lambda: lp_directory) if lp_directory is not None else _unused,
    )
    pages: dict[str, set[str]] = {}
    bases = {"gp": gp_base_url.rstrip("/") + "/", "lp": lp_base_url.rstrip("/") + "/"}
    if gp_html is not None:
        if not catalog.available("GP"):
            raise EnrichmentError(f"GP catalog unavailable: {catalog.status.get('GP')}")
        pages["gp"] = set(re.findall(r'data-url="(gp-[0-9]+\.html)"', gp_html))
    if lp_directory is not None:
        if not catalog.available("LP") or not catalog.available("LP_LINKS"):
            raise EnrichmentError(f"LP catalog unavailable: {catalog.status.get('LP_LINKS')}")
        pages["lp"] = {f"institution-{row['lpCode']}.html" for row in lp_directory["institutions"]}
    if not pages:
        raise EnrichmentError("no directory to link to")
    tagged, _ = tags.tag_archive_entries(archive, catalog, archive)
    enriched = copy.deepcopy(archive)
    counts: dict[str, object] = {"articles": 0}
    for kind in pages:
        counts.update({f"{kind}_linked_articles": 0, f"{kind}_links": 0, f"{kind}_kept_existing": 0})
    for entry, tagged_entry in zip(enriched, tagged):
        if [a.get("url") for a in entry.get("articles", [])] != [a.get("url") for a in tagged_entry.get("articles", [])]:
            raise EnrichmentError(f"article order changed while tagging {entry.get('reportDate')}")
        for article, candidate in zip(entry.get("articles", []), tagged_entry.get("articles", [])):
            counts["articles"] += 1
            for kind, directory_pages in pages.items():
                link_field, name_field, id_key, page_re = KINDS[kind]
                if article.get(link_field):
                    counts[f"{kind}_kept_existing"] += 1
                    continue
                names = set(article.get(name_field) or [])
                links = []
                for link in candidate.get(link_field) or []:
                    url = str(link.get("url", ""))
                    page = url.removeprefix(bases[kind])
                    if link.get("name") not in names or page == url or not page_re.fullmatch(page):
                        continue
                    if page not in directory_pages:
                        raise EnrichmentError(f"link outside the {kind.upper()} directory: {url}")
                    links.append({id_key: str(link.get(id_key, "")), "name": link["name"], "url": url})
                if links:
                    article[link_field] = links
                    counts[f"{kind}_linked_articles"] += 1
                    counts[f"{kind}_links"] += len(links)
    check_only_links_added(archive, enriched)
    return enriched, counts


def _without_links(archive: list[dict], keep_existing: list[dict]) -> list[dict]:
    """Undo only fills of an absent or empty link list; anything else stays as written."""
    stripped = copy.deepcopy(archive)
    for entry, original in zip(stripped, keep_existing):
        for article, before in zip(entry.get("articles", []), original.get("articles", [])):
            for link_field in LINK_FIELDS:
                if link_field in article and not before.get(link_field):
                    if link_field in before:
                        article[link_field] = before[link_field]
                    else:
                        del article[link_field]
    return stripped


def check_only_links_added(before: list[dict], after: list[dict]) -> None:
    if len(before) != len(after):
        raise EnrichmentError("issue count changed")
    if json.dumps(_without_links(after, before), ensure_ascii=False, sort_keys=True) != json.dumps(
        before, ensure_ascii=False, sort_keys=True
    ):
        raise EnrichmentError("a field other than the profile links changed")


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
    parser.add_argument("--lp-url", default=tags.lp_public_url())
    parser.add_argument("--kinds", default="gp,lp", help="link kinds to add: gp, lp or gp,lp")
    parser.add_argument("--report-out", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    archive = check_mirror(args.site_dir)
    kinds = [kind for kind in args.kinds.split(",") if kind]
    if not kinds or set(kinds) - set(KINDS):
        parser.error(f"unknown --kinds {args.kinds}")
    gp_html, lp_directory, snapshot_id, failed = None, None, "", []
    # One service being down must not keep the other kind from being added.
    if "gp" in kinds:
        try:
            gp_html, snapshot_id = fetch_gp_directory(args.gp_url)
        except (OSError, EnrichmentError) as exc:
            failed.append("gp")
            print(f"::warning::GP links skipped: {type(exc).__name__}", flush=True)
    if "lp" in kinds:
        try:
            lp_directory = tags.fetch_public_lp_directory(args.lp_url)
        except (OSError, LookupError) as exc:
            failed.append("lp")
            print(f"::warning::LP links skipped: {type(exc).__name__}", flush=True)
    enriched, counts = enrich(archive, gp_html, args.gp_url, lp_directory, args.lp_url)
    changed = enriched != archive
    distinct = sorted({link["url"] for e in enriched for a in e.get("articles", [])
                       for link_field in LINK_FIELDS for link in a.get(link_field) or []})
    summary = {"gp_snapshot_id": snapshot_id, "issues": len(enriched), "distinct_profiles": len(distinct),
               **counts, "unavailable": ",".join(failed) or "none", "applied": bool(args.apply and changed)}
    if args.apply and changed:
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
