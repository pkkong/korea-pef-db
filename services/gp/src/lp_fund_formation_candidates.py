#!/usr/bin/env python3
"""Review list: FSS funds that *might* be what an LP selection went into.

E-3 step 3 publishes a formed fund or an LP commitment only from a reviewed
official source (``data/lp_fund_commitments.json``). This tool only narrows
the search for reviewers: for each official selection in the LP public
context (``notices``), it lists FSS funds of the same manager established in
the following window. A manager often forms several vehicles (blind fund,
co-investment, 3의1/3의2 splits) and an LP may withdraw, so every row here is
a candidate, never a fact. Nothing here changes a public page.

Usage:
  python services/gp/src/lp_fund_formation_candidates.py \
      --context lp_public_notice_context.json --db pe.db \
      [--out exports/gp/lp_fund_formation_candidates.csv] [--window-days 730]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = REPO_ROOT / "exports" / "gp" / "lp_fund_formation_candidates.csv"
REVIEWED = REPO_ROOT / "data" / "lp_fund_commitments.json"
COLUMNS = (
    "program_id", "lp_name", "program_name", "selection_date", "gp_name", "fss_fund_id", "fund_name",
    "established_date", "days_after_selection", "fss_commitment_100mn", "joint_managers", "review_status",
)


def name_key(value: object) -> str:
    return re.sub(r"\s+|\(주\)|㈜|주식회사", "", str(value or ""))


def reviewed_keys(path: Path = REVIEWED) -> set[tuple[str, str]]:
    try:
        records = json.loads(path.read_text()).get("records", [])
    except (OSError, ValueError, AttributeError):
        return set()
    return {(str(r.get("program_id")), str(r.get("fss_fund_id"))) for r in records
            if isinstance(r, dict) and r.get("fss_fund_id")}


def candidates(context: dict, conn: sqlite3.Connection, window_days: int = 730,
               reviewed: set[tuple[str, str]] | None = None) -> list[dict[str, object]]:
    reviewed = reviewed or set()
    funds = conn.execute(
        "SELECT fund_id, fund_name, established_date, latest_commitment_trn_krw, latest_canonical_gp_names "
        "FROM fund_master WHERE COALESCE(established_date, '') <> ''"
    ).fetchall()
    by_gp: dict[str, list[tuple]] = {}
    for fund in funds:
        for name in str(fund[4] or "").split(";"):
            if name.strip():
                by_gp.setdefault(name_key(name), []).append(fund)
    rows = []
    for notice in context.get("notices") or []:
        try:
            selected = date.fromisoformat(str(notice.get("eventDate"))[:10])
        except ValueError:
            continue
        until = selected + timedelta(days=window_days)
        for gp_name in notice.get("selectedGpNames") or []:
            for fund in by_gp.get(name_key(gp_name), []):
                try:
                    established = date.fromisoformat(str(fund[2])[:10])
                except ValueError:
                    continue
                if not selected <= established <= until:
                    continue
                managers = [n.strip() for n in str(fund[4] or "").split(";") if n.strip()]
                rows.append({
                    "program_id": notice.get("noticeId", ""),
                    "lp_name": notice.get("lpName", ""),
                    "program_name": notice.get("programName", ""),
                    "selection_date": selected.isoformat(),
                    "gp_name": gp_name,
                    "fss_fund_id": str(fund[0]),
                    "fund_name": fund[1],
                    "established_date": established.isoformat(),
                    "days_after_selection": (established - selected).days,
                    "fss_commitment_100mn": round(float(fund[3]) * 10000, 1) if fund[3] else "",
                    "joint_managers": "; ".join(managers) if len(managers) > 1 else "",
                    "review_status": ("reviewed" if (str(notice.get("noticeId")), str(fund[0])) in reviewed
                                      else "candidate: official source needed"),
                })
    rows.sort(key=lambda r: (r["program_id"], r["gp_name"], r["established_date"], r["fund_name"]))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--context", type=Path, required=True, help="LP public notice context JSON")
    parser.add_argument("--db", type=Path, required=True, help="GP build database with fund_master")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--window-days", type=int, default=730)
    args = parser.parse_args(argv)
    context = json.loads(args.context.read_text())
    with sqlite3.connect(args.db) as conn:
        rows = candidates(context, conn, args.window_days, reviewed_keys())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"lp_fund_formation_candidates={len(rows)} out={args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
