"""Create the first sealed collection backup using a read-only PostgreSQL export."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from services.newsletter.src import newsletter_private_state as state
from services.newsletter.src import sync_newsletter_canonical_supabase as canonical
from services.newsletter.src.daily_news_common import normalize_url
from services.newsletter.src.newsletter_public_status import syncable_public_archive_snapshot

ROW_LIMIT = 100_000
EXPORT_BYTE_LIMIT = 128 * 1024 * 1024


def export_verified_state(conn, snapshot: dict, db_path: Path) -> dict[str, int]:
    from psycopg import sql

    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SET LOCAL statement_timeout = '30s'")
    expected_date = snapshot["report_date"]
    latest = conn.execute(
        "SELECT issue_date::text, article_count FROM public.newsletter_issues "
        "WHERE status = 'published' ORDER BY issue_date DESC LIMIT 1"
    ).fetchone()
    if latest != (expected_date, snapshot["article_count"]):
        raise state.PrivateStateError("database and mirror latest published issues differ")
    entry = next(item for item in snapshot["archive"] if item.get("reportDate") == expected_date)
    expected_urls = [normalize_url(article.get("url") or article.get("sourceUrl") or "") for article in entry["articles"]]
    actual_urls = [
        row[0] for row in conn.execute(
            "SELECT normalized_url FROM public.newsletter_public_issue_articles "
            "WHERE issue_date = %s ORDER BY rank, normalized_url",
            (expected_date,),
        )
    ]
    if not all(expected_urls) or expected_urls != actual_urls:
        raise state.PrivateStateError("published article URLs differ between database and mirror")

    rows_by_table: dict[str, list[dict[str, object]]] = {}
    export_bytes = 0
    for spec in canonical.TABLES:
        query = sql.SQL(
            "SELECT row_to_json(export_row)::text FROM "
            "(SELECT {} FROM public.{} ORDER BY {} LIMIT %s) AS export_row"
        ).format(
            sql.SQL(", ").join(map(sql.Identifier, spec.columns)),
            sql.Identifier(spec.supabase_table),
            sql.Identifier(spec.conflict_columns[0]),
        )
        rows: list[dict[str, object]] = []
        with conn.cursor(name="newsletter_recovery_export") as cursor:
            cursor.itersize = 100
            cursor.execute(query, (ROW_LIMIT + 1,))
            for (encoded,) in cursor:
                export_bytes += len(encoded.encode("utf-8"))
                if len(rows) >= ROW_LIMIT or export_bytes > EXPORT_BYTE_LIMIT:
                    raise state.PrivateStateError("newsletter collection export exceeds recovery limits")
                rows.append(json.loads(encoded))
        rows_by_table[spec.supabase_table] = rows
    if any(not rows_by_table[spec.supabase_table] for spec in
           (canonical.SOURCE_SPEC, canonical.RUN_SPEC, canonical.DOCUMENT_SPEC)):
        raise state.PrivateStateError("newsletter collection export is incomplete")
    return canonical.write_canonical_db(db_path, rows_by_table)


def main() -> int:
    import psycopg

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror-url", required=True)
    parser.add_argument("--source-run", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        key = state.load_key()
        dsn = os.environ.get("SUPABASE_DB_URL")
        if not key or not dsn:
            raise state.PrivateStateError("database connection and seal key are required")
        snapshot = syncable_public_archive_snapshot(
            requested_report_date="", mirror_url=args.mirror_url, label="seed",
        )
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "daily_news.sqlite"
            with psycopg.connect(dsn, connect_timeout=10, prepare_threshold=None) as conn:
                counts = export_verified_state(conn, snapshot, db_path)
            descriptor = state.seal(
                db_path, args.out_dir, report_date=snapshot["report_date"],
                canonical_status="synced", quality_verified=True,
                source_run=args.source_run, key=key,
            )
            blob = (args.out_dir / descriptor["asset_name"]).read_bytes()
            state.open_state(blob, descriptor, key, Path(directory) / "verified.sqlite")
        print("newsletter_private_seed=" + json.dumps({"report_date": snapshot["report_date"], **counts}))
    except psycopg.Error as exc:
        print(f"Newsletter read-only database export failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    except (state.PrivateStateError, canonical.CanonicalNewsletterError, RuntimeError, ValueError, OSError) as exc:
        print(f"Newsletter backup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
