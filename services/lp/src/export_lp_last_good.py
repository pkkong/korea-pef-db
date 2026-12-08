"""Export the committed LP public pages through a read-only recovery connection."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from services.lp.web.lp_last_good import (
    MAX_PAGES,
    LastGoodError,
    build_snapshot,
    describe,
    write_snapshot,
)

MAX_PUBLIC_BYTES = 64 * 1024 * 1024
PUBLIC_NAME_SQL = r"^(index|(program|institution|selected-gp)-[a-zA-Z0-9_-]+)[.]html$"
PUBLIC_PAGES_SQL = """
    FROM lp_program_private.program_state AS state
    CROSS JOIN LATERAL jsonb_each_text(state.pages) AS page(name, html)
    WHERE state.id = 1 AND page.name ~ %s
"""


def read_public_snapshot(connection) -> dict:
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    connection.execute("SET LOCAL statement_timeout = '45s'")
    connection.execute("SET LOCAL lock_timeout = '3s'")
    identity = connection.execute(
        "SELECT run_id, updated_at FROM lp_program_private.program_state WHERE id = 1"
    ).fetchone()
    if not identity:
        raise LastGoodError("LP has no committed publication")
    expected_count, expected_bytes = connection.execute(
        "SELECT count(*), coalesce(sum(octet_length(page.html)), 0) " + PUBLIC_PAGES_SQL,
        (PUBLIC_NAME_SQL,),
    ).fetchone()
    if not 0 < expected_count <= MAX_PAGES or expected_bytes > MAX_PUBLIC_BYTES:
        raise LastGoodError("LP page set is empty or exceeds the one-time recovery export limit")
    pages = dict(connection.execute("SELECT page.name, page.html " + PUBLIC_PAGES_SQL, (PUBLIC_NAME_SQL,)))
    run_id, updated_at = identity
    snapshot = build_snapshot(run_id, pages, published_at=updated_at.isoformat(), source="published-sql-recovery")
    if snapshot["page_count"] != expected_count:
        raise LastGoodError("LP page set changed or contains an unsupported page")
    return snapshot


def main() -> None:
    import psycopg

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        with psycopg.connect(os.environ["SUPABASE_DB_URL"], connect_timeout=10) as connection:
            snapshot = read_public_snapshot(connection)
        write_snapshot(snapshot, args.output)
    except Exception as error:
        # Driver errors may contain connection details. Only the type and our validation messages are safe.
        detail = str(error) if isinstance(error, LastGoodError) else type(error).__name__
        raise SystemExit(f"LP public recovery export failed ({detail})") from None
    print(json.dumps(describe(snapshot), ensure_ascii=False))


if __name__ == "__main__":
    main()
