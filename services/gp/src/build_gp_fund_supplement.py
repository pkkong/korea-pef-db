#!/usr/bin/env python3
"""Build funds.html for a verified GP snapshot without publishing a new one.

Inputs are only the verified GP copy (``gp_last_good``) and an FSS database
rebuilt from the versioned raw files in this repository. The build stops
unless the latest registry raw file hashes to the snapshot's ``source_sha256``
and the rebuilt fund master reports the snapshot period. GP profile links are
taken from the snapshot's own directory cards (``data-url`` + ``data-name``),
for names that occur on one card only, so a link can only point to a page
that is already public. Nothing is written to Supabase.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.gp.src import gp_fund_directory as fund_directory  # noqa: E402
from services.gp.src.sync_gp_public_read_model import (  # noqa: E402
    DEFAULT_REGISTRY,
    latest_registry_row,
    read_registry,
    sha256_file,
)
from services.gp.web import gp_fund_supplement as supplement_file  # noqa: E402
from services.gp.web import gp_last_good  # noqa: E402

_CARD_RE = re.compile(r'<article class="gp-card"(.*?)>', re.DOTALL)
_ATTR_RE = re.compile(r'\b(data-url|data-name)="([^"]*)"')


class FundSupplementBuildError(RuntimeError):
    pass


def snapshot_profile_pages(base: dict) -> dict[str, str]:
    """Card name -> profile page, for pages in the snapshot owned by one card."""
    pages = base["pages"]
    found: dict[str, set[str]] = {}
    for attrs in _CARD_RE.findall(pages["gps.html"]["html"]):
        values = {key: html.unescape(value) for key, value in _ATTR_RE.findall(attrs)}
        name = " ".join(values.get("data-name", "").split())
        url = values.get("data-url", "")
        if name and re.fullmatch(r"gp-[0-9]+\.html", url) and url in pages:
            found.setdefault(name, set()).add(url)
        elif name:
            found.setdefault(name, set()).add("")
    return {name: next(iter(urls)) for name, urls in found.items() if len(urls) == 1 and next(iter(urls))}


def check_source(base: dict, registry: Path) -> str:
    period = str(base.get("reporting_period") or "")
    row = latest_registry_row(read_registry(registry), period)
    digest = sha256_file(ROOT / row["local_file"])
    if digest != base.get("source_sha256"):
        raise FundSupplementBuildError(
            f"Versioned FSS raw file for {period} does not match the snapshot source ({digest[:12]})"
        )
    return digest


def build(db_path: Path, base_path: Path, report_date: str, registry: Path = DEFAULT_REGISTRY) -> tuple[dict, dict]:
    base = gp_last_good.read_snapshot(base_path)
    check_source(base, registry)
    profile_pages = snapshot_profile_pages(base)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        funds = fund_directory.read_fund_directory(conn, profile_pages)
    finally:
        conn.close()
    if not funds:
        raise FundSupplementBuildError("The rebuilt FSS database has no fund master")
    latest = max((str(f["period"]) for f in funds if f["active"]), default="")
    if latest != base["reporting_period"]:
        raise FundSupplementBuildError(f"Rebuilt fund period {latest} != snapshot {base['reporting_period']}")
    os.environ[fund_directory.FUND_DIRECTORY_FLAG] = "1"  # header shows the FUND tab
    from services.gp.src.gp_service_pages import _render_fund_directory_page

    page_html = _render_fund_directory_page(report_date, funds)
    summary = fund_directory.fund_directory_payload_summary(funds)
    linked = {f["fund_id"] for f in funds for gp in f["gps"] if gp.get("page")}
    supplement = {
        "schema": supplement_file.SCHEMA,
        "service": "gp",
        "base_snapshot_id": base["snapshot_id"],
        "base_source_sha256": base["source_sha256"],
        "base_reporting_period": base["reporting_period"],
        "base_content_sha256": base["content_sha256"],
        "source": "fss-versioned-raw",
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "report_date": report_date,
        "fund_count": len(funds),
        "active_fund_count": sum(1 for f in funds if f["active"]),
        "profile_link_count": len(set(re.findall(r'href="(gp-[0-9]+\.html)"', page_html))),
        "linked_fund_count": len(linked),
        "summary": summary,
        "page": {"sha256": supplement_file._sha256(page_html), "html": page_html},
    }
    return supplement_file.verify_supplement(supplement, base), base


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--base", type=Path, default=gp_last_good.DEFAULT_PATH)
    parser.add_argument("--output", type=Path, default=supplement_file.DEFAULT_PATH)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--date", required=True)
    args = parser.parse_args(argv)
    supplement, base = build(args.db, args.base, args.date, args.registry)
    supplement_file.write_supplement(supplement, base, args.output)
    print(json.dumps(supplement_file.describe(supplement) | {
        "fund_count": supplement["fund_count"], "profile_link_count": supplement["profile_link_count"]
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
