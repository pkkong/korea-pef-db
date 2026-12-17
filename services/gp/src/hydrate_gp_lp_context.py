#!/usr/bin/env python3
"""Attach public LP selection context to a temporary GP build database."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.shared.src.daily_news_common import GpAlias, load_gp_aliases, normalize_for_match  # noqa: E402
from services.gp.src import gp_context_last_good  # noqa: E402


# Retired legacy static LP export; used only when no Supabase contract is configured.
DEFAULT_LP_CONTEXT_URL = "https://pkkong.github.io/kpef-newsletter/lp-notices.json"
# LP public contract RPC (services/lp/supabase/migrations/20261113090000_lp_public_notice_context.sql).
LP_CONTEXT_RPC = "lp_public_notice_context"
CONTEXT_SOURCE = "gp_public_lp_context"
CONTEXT_VERSION = "lp-public-notice-context-v1"
NOTICE_ID_MODULUS = 8_000_000_000_000_000_000


class GPLPContextError(RuntimeError):
    pass


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


def _stable_notice_id(row: dict[str, object]) -> int:
    parts = [
        _clean(row.get("lpCode")),
        _clean(row.get("noticeId")),
        _clean(row.get("title")),
        _clean(row.get("eventDate")),
    ]
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()
    return int(digest[:16], 16) % NOTICE_ID_MODULUS


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table_name})")}


def ensure_lp_context_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lp_institution (
            lp_code TEXT PRIMARY KEY,
            lp_name TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lp_commitment_notice (
            notice_id INTEGER PRIMARY KEY,
            lp_code TEXT,
            source_type TEXT,
            event_type TEXT,
            event_date TEXT,
            announced_date TEXT,
            title TEXT,
            notice_url TEXT,
            asset_class TEXT,
            strategy TEXT,
            program_name TEXT,
            allocation_amount_krw_100mn REAL,
            commitment_amount_krw_100mn REAL,
            amount_confidence TEXT,
            public_visible INTEGER NOT NULL DEFAULT 1,
            discovered_at TEXT,
            context_source TEXT
        )
        """
    )
    required_columns = {
        "context_source": "TEXT",
        "discovered_at": "TEXT",
    }
    existing_columns = _table_columns(conn, "lp_commitment_notice")
    for column, column_type in required_columns.items():
        if column not in existing_columns:
            conn.execute(f"ALTER TABLE lp_commitment_notice ADD COLUMN {column} {column_type}")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lp_notice_gp_link (
            notice_id INTEGER NOT NULL,
            lp_code TEXT,
            source_gp_id INTEGER NOT NULL,
            gp_name TEXT,
            matched_alias TEXT,
            link_source TEXT NOT NULL,
            confidence TEXT NOT NULL DEFAULT 'high',
            PRIMARY KEY (notice_id, source_gp_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_gp_lp_context_link ON lp_notice_gp_link(source_gp_id, notice_id)"
    )
    # E-3 step 3: reviewed formation/commitment facts for FSS-identified funds.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lp_fund_commitment_link (
            fss_fund_id TEXT NOT NULL,
            lp_code TEXT,
            lp_name TEXT,
            program_name TEXT,
            program_url TEXT,
            stage TEXT NOT NULL,
            fund_name TEXT,
            amount_krw INTEGER,
            as_of TEXT,
            source_url TEXT NOT NULL
        )
        """
    )
    # Officially sourced formations that follow a selection shown on the GP
    # profile. Kept apart from FSS funds: a row here is never a fund row.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lp_notice_gp_formation (
            notice_id INTEGER NOT NULL,
            source_gp_id INTEGER NOT NULL,
            fund_name TEXT,
            amount_krw INTEGER,
            as_of TEXT,
            source_url TEXT NOT NULL,
            source_kind TEXT,
            fund_name_is_legal INTEGER,
            PRIMARY KEY (notice_id, source_gp_id, fund_name)
        )
        """
    )
    formation_columns = _table_columns(conn, "lp_notice_gp_formation")
    for column, column_type in (("source_kind", "TEXT"), ("fund_name_is_legal", "INTEGER")):
        if column not in formation_columns:
            conn.execute(f"ALTER TABLE lp_notice_gp_formation ADD COLUMN {column} {column_type}")


def _validate_payload(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise GPLPContextError("LP public context is not an object")
    if _clean(payload.get("schemaVersion")) != CONTEXT_VERSION:
        raise GPLPContextError("LP public context schema version is unsupported")
    if not isinstance(payload.get("notices"), list):
        raise GPLPContextError("LP public context notices must be a list")
    return payload


def fetch_context(context_url: str) -> dict[str, object]:
    request = Request(context_url, headers={"User-Agent": "kpef-gp-lp-context/1.0"})
    with urlopen(request, timeout=30) as response:
        return _validate_payload(json.loads(response.read().decode("utf-8")))


def fetch_context_rpc(supabase_url: str, api_key: str) -> dict[str, object]:
    """Read the LP service's published public contract through its read-only RPC."""
    request = Request(
        f"{supabase_url.rstrip('/')}/rest/v1/rpc/{LP_CONTEXT_RPC}",
        data=b"{}",
        method="POST",
        headers={
            "apikey": api_key,
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "kpef-gp-lp-context/1.0",
        },
    )
    with urlopen(request, timeout=30) as response:
        return _validate_payload(json.loads(response.read().decode("utf-8")))


def _aliases_by_normalized_name(aliases: list[GpAlias]) -> dict[str, list[GpAlias]]:
    by_name: dict[str, list[GpAlias]] = {}
    for alias in aliases:
        by_name.setdefault(alias.alias_norm, []).append(alias)
    return by_name


def _selected_gp_matches(value: object, aliases_by_name: dict[str, list[GpAlias]]) -> list[GpAlias]:
    raw_names = value if isinstance(value, list) else []
    matches: list[GpAlias] = []
    seen_gp_ids: set[int] = set()
    for raw_name in raw_names:
        normalized_name = normalize_for_match(_clean(raw_name))
        candidates = aliases_by_name.get(normalized_name, [])
        candidate_gp_ids = {candidate.gp_id for candidate in candidates}
        if len(candidate_gp_ids) != 1 or not candidates:
            continue
        candidate = sorted(candidates, key=lambda item: (-len(item.alias_norm), item.alias_name))[0]
        if candidate.gp_id not in seen_gp_ids:
            seen_gp_ids.add(candidate.gp_id)
            matches.append(candidate)
    return matches


def _number(value: object) -> float | None:
    try:
        parsed = float(str(value or "").replace(",", ""))
    except ValueError:
        return None
    return parsed if parsed > 0 else None


FUND_COMMITMENT_STAGES = {"formed", "committed", "paid_in", "withdrawn"}


def _hydrate_fund_commitments(conn: sqlite3.Connection, payload: dict[str, object]) -> int:
    """Copy LP-reviewed fund facts; a context without them (older LP) adds none."""
    conn.execute("DELETE FROM lp_fund_commitment_link")
    rows = payload.get("fundCommitments")
    if not isinstance(rows, list):
        return 0
    count = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        fund_id = _clean(row.get("fssFundId"))
        stage = _clean(row.get("stage"))
        source_url = _clean(row.get("sourceUrl"))
        program_url = _clean(row.get("programUrl"))
        amount = row.get("amountKrw")
        if (not fund_id.isdigit() or stage not in FUND_COMMITMENT_STAGES or not source_url.startswith("https://")
                or not program_url.startswith("https://")):
            continue
        conn.execute(
            "INSERT INTO lp_fund_commitment_link VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (fund_id, _clean(row.get("lpCode")), _clean(row.get("lpName")), _clean(row.get("programName")),
             program_url, stage, _clean(row.get("fundName")),
             amount if isinstance(amount, int) and not isinstance(amount, bool) and amount > 0 else None,
             _clean(row.get("asOf")), source_url),
        )
        count += 1
    return count


def _positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _hydrate_notice_formations(
    conn: sqlite3.Connection,
    payload: dict[str, object],
    aliases_by_name: dict[str, list[GpAlias]],
    linked_notices: dict[str, tuple[int, set[int]]],
) -> int:
    """Attach a formed fund to the selection it follows, for the same GP.

    The LP contract row names its program page (``programUrl``), the same page
    the selection notice links to (``noticeUrl``). A formation is kept only when
    that selection is already linked to the GP the row names, so nothing is
    joined by fund name, date or FSS ID.
    """
    conn.execute("DELETE FROM lp_notice_gp_formation")
    rows = payload.get("fundCommitments")
    if not isinstance(rows, list):
        return 0
    count = 0
    for row in rows:
        if not isinstance(row, dict) or _clean(row.get("stage")) != "formed":
            continue
        source_url = _clean(row.get("sourceUrl"))
        linked = linked_notices.get(_clean(row.get("programUrl")))
        if not linked or not source_url.startswith("https://"):
            continue
        notice_id, notice_gp_ids = linked
        matches = _selected_gp_matches([row.get("gpName")], aliases_by_name)
        if len(matches) != 1 or matches[0].gp_id not in notice_gp_ids:
            continue
        legal = row.get("fundNameIsLegal")
        cursor = conn.execute(
            "INSERT OR IGNORE INTO lp_notice_gp_formation (notice_id, source_gp_id, fund_name, amount_krw, as_of, "
            "source_url, source_kind, fund_name_is_legal) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (notice_id, matches[0].gp_id, _clean(row.get("fundName")), _positive_int(row.get("amountKrw")),
             _clean(row.get("asOf")), source_url, _clean(row.get("sourceKind")),
             int(legal) if isinstance(legal, bool) else None),
        )
        count += cursor.rowcount
    return count


def hydrate_context(db_path: Path, payload: dict[str, object]) -> dict[str, int]:
    if not db_path.is_file():
        raise GPLPContextError(f"GP build database is missing: {db_path}")
    aliases = load_gp_aliases(db_path)
    if not aliases:
        raise GPLPContextError("GP alias set is empty; build GP profiles before hydrating LP context")
    aliases_by_name = _aliases_by_normalized_name(aliases)
    rows = [row for row in payload.get("notices", []) if isinstance(row, dict)]
    linked_notice_count = 0
    linked_gp_ids: set[int] = set()
    link_count = 0
    linked_notices: dict[str, tuple[int, set[int]]] = {}
    with sqlite3.connect(db_path) as conn:
        ensure_lp_context_schema(conn)
        conn.execute("DELETE FROM lp_notice_gp_link WHERE link_source = ?", (CONTEXT_SOURCE,))
        conn.execute("DELETE FROM lp_commitment_notice WHERE context_source = ?", (CONTEXT_SOURCE,))
        for row in rows:
            gp_matches = _selected_gp_matches(row.get("selectedGpNames"), aliases_by_name)
            if not gp_matches:
                continue
            notice_id = _stable_notice_id(row)
            lp_code = _clean(row.get("lpCode"))
            lp_name = _clean(row.get("lpName")) or lp_code
            if lp_code and lp_name:
                conn.execute(
                    "INSERT OR REPLACE INTO lp_institution (lp_code, lp_name) VALUES (?, ?)",
                    (lp_code, lp_name),
                )
            conn.execute(
                """
                INSERT INTO lp_commitment_notice (
                    notice_id, lp_code, source_type, event_type, event_date,
                    announced_date, title, notice_url, asset_class, strategy,
                    program_name, allocation_amount_krw_100mn,
                    commitment_amount_krw_100mn, amount_confidence, public_visible,
                    discovered_at, context_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    notice_id,
                    lp_code,
                    "public_context",
                    _clean(row.get("eventType")),
                    _clean(row.get("eventDate")),
                    _clean(row.get("announcedDate")),
                    _clean(row.get("title")) or "LP 출자 이력",
                    _clean(row.get("noticeUrl")),
                    _clean(row.get("assetClass")),
                    _clean(row.get("strategy")),
                    _clean(row.get("programName")),
                    _number(row.get("allocationAmount")),
                    None,
                    "public_context",
                    _clean(payload.get("reportDate")),
                    CONTEXT_SOURCE,
                ),
            )
            linked_notice_count += 1
            notice_url = _clean(row.get("noticeUrl"))
            if notice_url:
                linked_notices[notice_url] = (notice_id, {alias.gp_id for alias in gp_matches})
            for alias in gp_matches:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO lp_notice_gp_link (
                        notice_id, lp_code, source_gp_id, gp_name, matched_alias,
                        link_source, confidence
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        notice_id,
                        lp_code,
                        alias.gp_id,
                        alias.canonical_name,
                        alias.alias_name,
                        CONTEXT_SOURCE,
                        "high",
                    ),
                )
                link_count += 1
                linked_gp_ids.add(alias.gp_id)
        fund_link_count = _hydrate_fund_commitments(conn, payload)
        formation_count = _hydrate_notice_formations(conn, payload, aliases_by_name, linked_notices)
    return {
        "fund_commitment_links": fund_link_count,
        "selection_formations": formation_count,
        "public_notices": len(rows),
        "linked_notices": linked_notice_count,
        "lp_gp_links": link_count,
        "linked_gp_count": len(linked_gp_ids),
    }


def with_retries(fetch, attempts: int = 3, delays: tuple[float, ...] = (3.0, 10.0)):
    """Retry a contract read on network errors; validation errors fail at once."""
    for attempt in range(attempts):
        try:
            return fetch()
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(delays[min(attempt, len(delays) - 1)])
    raise AssertionError("unreachable")


LAST_GOOD_KIND = "lp_context"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hydrate a temporary GP build DB from public LP notice context")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--context-url", help="read a static context file instead of the LP Supabase contract")
    parser.add_argument(
        "--last-good",
        type=Path,
        help="previous good context file: reused when the read fails or is empty, refreshed after a good read",
    )
    args = parser.parse_args(argv)
    supabase_url = os.environ.get("SUPABASE_URL", "")
    api_key = os.environ.get("SUPABASE_PUBLISHABLE_KEY") or os.environ.get("SUPABASE_ANON_KEY", "")
    context_source = "live"
    last_good_info = None
    try:
        if args.context_url or not (supabase_url and api_key):
            payload = with_retries(lambda: fetch_context(args.context_url or DEFAULT_LP_CONTEXT_URL))
        else:
            payload = with_retries(lambda: fetch_context_rpc(supabase_url, api_key))
        if args.last_good and not payload.get("notices"):
            raise GPLPContextError("LP public context has no notices")
    except (OSError, ValueError, GPLPContextError) as exc:
        if not args.last_good:
            print(f"FAIL GP LP context: {exc}", file=sys.stderr)
            return 1
        try:
            payload, last_good_info = gp_context_last_good.load(args.last_good, LAST_GOOD_KIND, _validate_payload)
        except (ValueError, GPLPContextError) as fallback_error:
            print(f"FAIL GP LP context: {exc}; {fallback_error}", file=sys.stderr)
            return 1
        context_source = "last_good"
        print(
            f"::warning::GP LP context read failed ({type(exc).__name__}); using previous good context read at "
            f"{last_good_info['read_at']}",
            file=sys.stderr,
        )
    try:
        result = hydrate_context(args.db, payload)
    except (OSError, ValueError, sqlite3.Error, GPLPContextError) as exc:
        print(f"FAIL GP LP context: {exc}", file=sys.stderr)
        return 1
    if context_source == "live" and args.last_good:
        try:
            last_good_info = gp_context_last_good.save(
                args.last_good, LAST_GOOD_KIND, payload, item_count=len(payload.get("notices", []))
            )
        except (OSError, ValueError) as exc:
            print(f"::warning::GP LP context last-good copy not updated: {exc}", file=sys.stderr)
    result = {**result, "context_source": context_source}
    if last_good_info:
        result["last_good"] = last_good_info
    print("gp_lp_context=" + json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
