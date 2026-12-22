#!/usr/bin/env python3
"""Pin the GP and LP directories the Brief tags against, from published copies.

The Brief reads the GP directory (``gps.html``) and the LP institution
directory (``institution-directory.html``) from the sibling services at build
time. When both their live sites and Supabase are down, the build falls back
to ``services/newsletter/data/published_directories.json``: names, GP numbers
and institution codes copied from the last verified publication.

Input is the "last good" export each service publishes
(``kpef-gp-last-good-v1`` / ``kpef-lp-last-good-v1``, made by the
``Prepare verified public recovery copy`` workflow). Every page used must match
the sha256 recorded next to it, the GP export must name its snapshot and the
LP export its run, and each directory must be full size, or nothing is written.

    python3 services/newsletter/src/pin_public_directories.py \\
        --gp gp-public-last-good.json.gz --lp lp-public-last-good.json.gz
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from html import unescape
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.newsletter.src.newsletter_entity_tags import (  # noqa: E402
    GP_DIRECTORY_ACTIVE_RE,
    GP_DIRECTORY_CARD_RE,
    GP_DIRECTORY_MIN_CARDS,
    GP_DIRECTORY_NAME_RE,
    GP_DIRECTORY_URL_RE,
    PINNED_DIRECTORIES,
    PINNED_DIRECTORIES_SCHEMA,
    parse_lp_directory,
)


def _load(path: Path) -> dict:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: not an object")
    return payload


def _verified_page(export: dict, page: str) -> str:
    entry = (export.get("pages") or {}).get(page)
    if not isinstance(entry, dict) or not isinstance(entry.get("html"), str):
        raise ValueError(f"{export.get('service')}: {page} missing")
    html = entry["html"]
    digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
    if digest != entry.get("sha256"):
        raise ValueError(f"{export.get('service')}: {page} sha256 mismatch")
    return html


def gp_pin(export: dict) -> dict:
    if export.get("schema") != "kpef-gp-last-good-v1" or export.get("service") != "gp":
        raise ValueError("gp: not a kpef-gp-last-good-v1 export")
    if not export.get("snapshot_id"):
        raise ValueError("gp: export names no snapshot")
    html = _verified_page(export, "gps.html")
    profiles = {name[3:-5] for name in export["pages"] if re.fullmatch(r"gp-[0-9]+[.]html", name)}
    cards = []
    for match in GP_DIRECTORY_CARD_RE.finditer(html):
        attrs = match.group(1)
        name_match = GP_DIRECTORY_NAME_RE.search(attrs)
        if not name_match:
            continue
        url_match = GP_DIRECTORY_URL_RE.search(attrs)
        gp_id = url_match.group(1) if url_match else ""
        if gp_id and gp_id not in profiles:
            raise ValueError(f"gp: card links gp-{gp_id}.html, which the export does not publish")
        cards.append([" ".join(unescape(name_match.group(1)).split()), gp_id,
                      1 if GP_DIRECTORY_ACTIVE_RE.search(attrs) else 0])
    if len(cards) < GP_DIRECTORY_MIN_CARDS:
        raise ValueError(f"gp: directory too small ({len(cards)} cards)")
    return {
        "snapshot_id": export["snapshot_id"],
        "reporting_period": export.get("reporting_period", ""),
        "as_of_date": export.get("as_of_date", ""),
        "published_at": export.get("published_at", ""),
        "page_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "cards": cards,
    }


def lp_pin(export: dict) -> dict:
    if export.get("schema") != "kpef-lp-last-good-v1" or export.get("service") != "lp":
        raise ValueError("lp: not a kpef-lp-last-good-v1 export")
    if not export.get("run_id"):
        raise ValueError("lp: export names no run")
    html = _verified_page(export, "institution-directory.html")
    payload = parse_lp_directory(html)  # raises below the minimum row count
    institutions = []
    for row in payload["institutions"]:
        page = f"institution-{row['lpCode']}.html"
        _verified_page(export, page)  # a listed institution must have its own published page
        institutions.append([row["lpCode"], row["lpName"]])
    return {
        "run_id": export["run_id"],
        "published_at": export.get("published_at", ""),
        "page_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "institutions": institutions,
    }


def render_pin(pin: dict) -> str:
    """JSON with one directory row per line, so a re-pin shows as a readable diff."""
    text = json.dumps(pin, ensure_ascii=False, indent=1)
    return re.sub(r"\[\n\s+([^\[\]{}]*?)\n\s+\]",
                  lambda m: "[" + re.sub(r",\n\s+", ", ", m.group(1)) + "]", text) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--gp", type=Path, required=True, help="gp-public-last-good.json(.gz)")
    parser.add_argument("--lp", type=Path, required=True, help="lp-public-last-good.json(.gz)")
    parser.add_argument("--out", type=Path, default=PINNED_DIRECTORIES)
    args = parser.parse_args(argv)
    try:
        pin = {"schema": PINNED_DIRECTORIES_SCHEMA, "gp": gp_pin(_load(args.gp)), "lp": lp_pin(_load(args.lp))}
    except (OSError, ValueError, LookupError) as exc:
        print(f"pin_public_directories: {exc}", file=sys.stderr)
        return 1
    args.out.write_text(render_pin(pin), encoding="utf-8")
    print(f"pinned gp={pin['gp']['snapshot_id']} cards={len(pin['gp']['cards'])} "
          f"lp={pin['lp']['run_id']} institutions={len(pin['lp']['institutions'])} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
