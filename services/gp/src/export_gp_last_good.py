"""Export the published GP public pages through a read-only recovery connection."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from services.gp.web.gp_last_good import GPLastGoodError, build_snapshot, describe, write_snapshot

MAX_PAGES = 5000
MAX_PUBLIC_BYTES = 256 * 1024 * 1024


def read_public_snapshot(connection) -> dict:
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    connection.execute("SET LOCAL statement_timeout = '45s'")
    connection.execute("SET LOCAL lock_timeout = '3s'")
    identities = connection.execute(
        """
        SELECT snapshot_id, reporting_period, as_of_date, source_sha256, published_at
        FROM public.gp_public_snapshots
        WHERE status = 'published' AND published_at IS NOT NULL
        LIMIT 2
        """
    ).fetchall()
    if len(identities) != 1:
        raise GPLastGoodError("GP must have one published snapshot")
    snapshot_id, period, as_of_date, source_sha256, published_at = identities[0]
    expected_count, expected_bytes = connection.execute(
        """
        SELECT count(*), coalesce(sum(octet_length(page_html)), 0)
        FROM public.gp_public_pages
        WHERE snapshot_id = %s
        """,
        (snapshot_id,),
    ).fetchone()
    if not 0 < expected_count <= MAX_PAGES or expected_bytes > MAX_PUBLIC_BYTES:
        raise GPLastGoodError("GP page set is empty or exceeds the one-time recovery export limit")
    pages = {}
    for name, html, expected_sha in connection.execute(
        """
        SELECT page_path, page_html, content_sha256
        FROM public.gp_public_pages
        WHERE snapshot_id = %s
        """,
        (snapshot_id,),
    ):
        if not html or hashlib.sha256(html.encode("utf-8")).hexdigest() != expected_sha:
            raise GPLastGoodError(f"GP published page hash mismatch: {name}")
        pages[name] = html
    if len(pages) != expected_count:
        raise GPLastGoodError("GP published page count does not match the export")
    identity = {
        "snapshot_id": snapshot_id,
        "reporting_period": period,
        "as_of_date": as_of_date.isoformat(),
        "source_sha256": source_sha256,
        "published_at": published_at.isoformat(),
    }
    return build_snapshot(identity, pages, source="published-sql-recovery")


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
        detail = str(error) if isinstance(error, GPLastGoodError) else type(error).__name__
        raise SystemExit(f"GP public recovery export failed ({detail})") from None
    print(json.dumps(describe(snapshot), ensure_ascii=False))


if __name__ == "__main__":
    main()
