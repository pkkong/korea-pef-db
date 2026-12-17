#!/usr/bin/env python3
"""Synchronize the private newsletter collection database with Supabase.

The collector still uses SQLite-compatible SQL, but that database is an
ephemeral build adapter. Supabase owns the durable source, run, document,
classification, review, and raw-html records.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.shared.src.daily_news_common import (  # noqa: E402
    DEFAULT_SCHEMA,
    DEFAULT_SOURCES,
    load_sources,
    now_utc_iso,
)
from services.newsletter.src.newsletter_atomic_sync import publish_atomic  # noqa: E402


DEFAULT_PAYLOAD_OUT = REPO_ROOT / "exports" / "daily_news" / "newsletter_canonical_payload.json"
REST_PAGE_SIZE = 500
REST_BATCH_SIZE = 250
MAX_REST_BATCH_BYTES = 750_000
RAW_BUCKET = "newsletter-raw"
RAW_HTML_CACHE_DAYS = 30
BASELINE_TABLE = "newsletter_sync_baseline"
# Version 2: digests compare normalized instants/numbers (see _normalize_value).
BASELINE_VERSION = "2"
RETRIABLE_HTTP_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}


class CanonicalNewsletterError(RuntimeError):
    pass


class SupabaseRestrictedError(CanonicalNewsletterError):
    """Supabase refused service for the whole project (HTTP 402, e.g. egress quota).

    Retrying cannot help until the restriction is lifted, so callers stop at once
    and may fall back to a verified, Supabase-independent private state.
    """


EXIT_SUPABASE_RESTRICTED = 3

# Counters only: service stage, call counts, rows and bytes. Never row content or keys.
IO_STATS: dict[str, int] = {
    "calls": 0,
    "errors": 0,
    "restricted": 0,
    "response_wire_bytes": 0,
    "response_bytes": 0,
    "request_bytes": 0,
    "rows_read": 0,
}


def _count(name: str, amount: int = 1) -> None:
    IO_STATS[name] = IO_STATS.get(name, 0) + amount


def io_stats_line() -> str:
    return "canonical_newsletter_io=" + json.dumps(IO_STATS, sort_keys=True)


@dataclass(frozen=True)
class TableSpec:
    sqlite_table: str
    supabase_table: str
    columns: tuple[str, ...]
    conflict_columns: tuple[str, ...]


TABLES = (
    TableSpec(
        "news_source",
        "newsletter_canonical_sources",
        (
            "source_code", "source_name", "source_kind", "locator", "publisher",
            "homepage_url", "article_url_regex", "must_contain", "allowed_publishers",
            "default_tags", "is_active", "notes", "created_at", "updated_at",
        ),
        ("source_code",),
    ),
    TableSpec(
        "news_run",
        "newsletter_canonical_runs",
        (
            "run_id", "run_date", "started_at", "ended_at", "status", "discovered_count",
            "fetched_count", "inserted_count", "relevant_count", "notes",
        ),
        ("run_id",),
    ),
    TableSpec(
        "news_document",
        "newsletter_canonical_documents",
        (
            "news_id", "run_id", "source_code", "source_url", "normalized_source_url",
            "source_domain", "publisher", "title", "published_at", "discovered_at",
            "fetched_at", "document_type", "language_code", "raw_html_path",
            "meta_description", "excerpt_text", "body_text", "content_hash",
            "relevance_score", "relevance_label", "comment_text", "review_status",
            "is_pe_relevant", "raw_payload", "created_at", "updated_at",
        ),
        ("news_id",),
    ),
    TableSpec(
        "news_tag",
        "newsletter_canonical_tags",
        ("tag_id", "news_id", "tag_type", "tag_value", "tag_source", "confidence", "created_at"),
        ("tag_id",),
    ),
    TableSpec(
        "news_entity_link",
        "newsletter_canonical_entity_links",
        (
            "link_id", "news_id", "entity_type", "entity_ref", "entity_name",
            "matched_alias", "match_field", "link_source", "confidence", "created_at",
        ),
        ("link_id",),
    ),
)
SOURCE_SPEC, RUN_SPEC, DOCUMENT_SPEC, TAG_SPEC, ENTITY_SPEC = TABLES


def _supabase_url() -> str:
    value = os.environ.get("SUPABASE_URL", "").rstrip("/")
    if not value:
        raise CanonicalNewsletterError("SUPABASE_URL is required")
    return value


def _supabase_key() -> str:
    value = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SECRET_KEY")
    if not value:
        raise CanonicalNewsletterError("SUPABASE_SERVICE_ROLE_KEY or SUPABASE_SECRET_KEY is required")
    return value


def _is_restricted(status: int, detail: str) -> bool:
    return status == 402 or "exceed_egress_quota" in detail or "Service for this project is restricted" in detail


def _request(url: str, *, method: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> Any:
    request_headers = {
        "apikey": _supabase_key(),
        "Authorization": f"Bearer {_supabase_key()}",
        # Supabase egress is billed on bytes sent; JSON compresses roughly 4-6x.
        "Accept-Encoding": "gzip",
        **(headers or {}),
    }
    last_error: BaseException | None = None
    for attempt in range(4):
        request = Request(url, data=body, method=method, headers=request_headers)
        _count("calls")
        _count("request_bytes", len(body or b""))
        try:
            with urlopen(request, timeout=60) as response:
                wire = response.read()
                encoding = (response.headers.get("Content-Encoding") or "").lower()
                payload = gzip.decompress(wire) if encoding == "gzip" else wire
                _count("response_wire_bytes", len(wire))
                _count("response_bytes", len(payload))
                raw = payload.decode("utf-8")
                return json.loads(raw) if raw else None
        except HTTPError as exc:
            _count("errors")
            detail = exc.read().decode("utf-8", errors="replace")
            if _is_restricted(exc.code, detail):
                _count("restricted")
                raise SupabaseRestrictedError(
                    f"Supabase {method} request failed: HTTP {exc.code} project restricted "
                    "(supabase_restricted=exceed_egress_quota); not retried"
                ) from exc
            if exc.code not in RETRIABLE_HTTP_STATUS_CODES or attempt == 3:
                raise CanonicalNewsletterError(f"Supabase {method} request failed: HTTP {exc.code} {detail}") from exc
            last_error = exc
        except (URLError, TimeoutError, ConnectionResetError) as exc:
            _count("errors")
            if attempt == 3:
                raise CanonicalNewsletterError(f"Supabase {method} request failed: {exc}") from exc
            last_error = exc
        time.sleep(min(8.0, 0.75 * (2**attempt)))
    raise CanonicalNewsletterError(f"Supabase {method} request failed: {last_error}")


def _rest_request(
    resource: str,
    *,
    method: str = "GET",
    query: dict[str, str] | None = None,
    payload: object | None = None,
    prefer: str | None = None,
) -> Any:
    url = f"{_supabase_url()}/rest/v1/{resource}"
    if query:
        url = f"{url}?{urlencode(query)}"
    headers = {"Content-Type": "application/json"}
    if prefer:
        headers["Prefer"] = prefer
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if payload is not None else None
    try:
        return _request(url, method=method, body=body, headers=headers)
    except SupabaseRestrictedError as exc:
        raise SupabaseRestrictedError(f"{resource}: {exc}") from exc
    except CanonicalNewsletterError as exc:
        raise CanonicalNewsletterError(f"{resource}: {exc}") from exc


def _read_all(
    resource: str,
    *,
    select: str | None = None,
    filters: dict[str, str] | None = None,
    order: str | None = None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    offset = 0
    while True:
        query = {**(filters or {}), "limit": str(REST_PAGE_SIZE), "offset": str(offset)}
        if select:
            query["select"] = select
        if order:
            query["order"] = order
        page = _rest_request(resource, query=query)
        if not isinstance(page, list):
            raise CanonicalNewsletterError(f"Supabase {resource} returned a non-list payload")
        typed_page = [row for row in page if isinstance(row, dict)]
        _count("rows_read", len(typed_page))
        rows.extend(typed_page)
        if len(typed_page) < REST_PAGE_SIZE:
            return rows
        offset += len(typed_page)


def _batched(rows: list[dict[str, object]]) -> list[list[dict[str, object]]]:
    batches: list[list[dict[str, object]]] = []
    current: list[dict[str, object]] = []
    current_bytes = 2
    for row in rows:
        row_bytes = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if current and (len(current) >= REST_BATCH_SIZE or current_bytes + row_bytes > MAX_REST_BATCH_BYTES):
            batches.append(current)
            current = []
            current_bytes = 2
        current.append(row)
        current_bytes += row_bytes
    if current:
        batches.append(current)
    return batches


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table_name,)
    ).fetchone() is not None


def _json_value(value: object) -> object:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return {"raw": value}
    return value if value is not None else {}


def _sqlite_rows(conn: sqlite3.Connection, spec: TableSpec) -> list[dict[str, object]]:
    if not _table_exists(conn, spec.sqlite_table):
        return []
    source_columns = ["raw_payload_json AS raw_payload" if column == "raw_payload" else column for column in spec.columns]
    rows = conn.execute(
        f'SELECT {", ".join(source_columns)} FROM "{spec.sqlite_table}" ORDER BY rowid'
    ).fetchall()
    result: list[dict[str, object]] = []
    for row in rows:
        item = {column: row[column] for column in spec.columns}
        if spec is SOURCE_SPEC:
            item["is_active"] = bool(item["is_active"])
        elif spec is DOCUMENT_SPEC:
            item["is_pe_relevant"] = bool(item["is_pe_relevant"])
            item["raw_payload"] = _json_value(item["raw_payload"])
        result.append(item)
    return result


def _normalize_value(value: object) -> object:
    """Make local SQLite values and PostgreSQL round-trips compare equal.

    TIMESTAMPTZ comes back with a different offset/fraction spelling and
    NUMERIC as a JSON number, so digests compare instants and numeric values.
    """
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return repr(float(value))
    if isinstance(value, str) and len(value) >= 16 and value[4:5] == "-" and value[10:11] in ("T", " "):
        parsed = _parse_utc_timestamp(value)
        if parsed is not None:
            return parsed.isoformat(timespec="microseconds")
    if isinstance(value, dict):
        return {key: _normalize_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_value(item) for item in value]
    return value


def _row_digest(row: dict[str, object]) -> str:
    encoded = json.dumps(_normalize_value(row), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _baseline_entries(payload: dict[str, list[dict[str, object]]]) -> dict[tuple[str, str], str]:
    """Compare restored SQLite values, avoiding PostgreSQL/SQLite type differences."""
    entries: dict[tuple[str, str], str] = {}
    for spec in TABLES:
        rows = payload[spec.supabase_table]
        if spec in (TAG_SPEC, ENTITY_SPEC):
            by_document: dict[str, list[str]] = {}
            for row in rows:
                by_document.setdefault(str(row["news_id"]), []).append(_row_digest(row))
            for news_id, digests in by_document.items():
                entries[(spec.supabase_table, news_id)] = _row_digest({"rows": sorted(digests)})
        else:
            key = spec.conflict_columns[0]
            for row in rows:
                entries[(spec.supabase_table, str(row[key]))] = _row_digest(row)
    return entries


def _save_baseline(conn: sqlite3.Connection) -> None:
    payload = {spec.supabase_table: _sqlite_rows(conn, spec) for spec in TABLES}
    conn.execute(f"DROP TABLE IF EXISTS {BASELINE_TABLE}")
    conn.execute(f"CREATE TABLE {BASELINE_TABLE} (table_name TEXT, row_key TEXT, digest TEXT NOT NULL, PRIMARY KEY (table_name, row_key))")
    conn.executemany(
        f"INSERT INTO {BASELINE_TABLE} VALUES (?, ?, ?)",
        [(table, key, digest) for (table, key), digest in _baseline_entries(payload).items()],
    )
    # A marker distinguishes an empty restored collection from no baseline.
    conn.execute(f"INSERT INTO {BASELINE_TABLE} VALUES ('version', '1', '{BASELINE_VERSION}')")


def prepare_payload(db_path: Path) -> dict[str, list[dict[str, object]]]:
    if not db_path.is_file():
        raise CanonicalNewsletterError(f"SQLite collection database does not exist: {db_path}")
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        payload = {spec.supabase_table: _sqlite_rows(conn, spec) for spec in TABLES}
        # Standalone imports without a restored baseline retain full-sync support.
        if not _table_exists(conn, BASELINE_TABLE):
            return payload
        baseline = {(row["table_name"], row["row_key"]): row["digest"]
                    for row in conn.execute(f"SELECT * FROM {BASELINE_TABLE}")}
        if baseline.pop(("version", "1"), None) != BASELINE_VERSION:
            raise CanonicalNewsletterError("Unrecognized newsletter sync baseline")

    current = _baseline_entries(payload)
    changed_documents = {
        key for (table, key), digest in current.items()
        if table == DOCUMENT_SPEC.supabase_table and baseline.get((table, key)) != digest
    }
    # Changes/removals in tags or entity links also require their owning document.
    for (table, key) in current.keys() | baseline.keys():
        if table in (TAG_SPEC.supabase_table, ENTITY_SPEC.supabase_table):
            if current.get((table, key)) != baseline.get((table, key)):
                changed_documents.add(key)
    document_ids = {str(row["news_id"]) for row in payload[DOCUMENT_SPEC.supabase_table]}
    if not changed_documents <= document_ids:
        raise CanonicalNewsletterError("Changed newsletter links reference a missing document")
    delta: dict[str, list[dict[str, object]]] = {}
    for spec in TABLES:
        rows = payload[spec.supabase_table]
        if spec in (DOCUMENT_SPEC, TAG_SPEC, ENTITY_SPEC):
            delta[spec.supabase_table] = [row for row in rows if str(row["news_id"]) in changed_documents]
        else:
            key_column = spec.conflict_columns[0]
            delta[spec.supabase_table] = [row for row in rows if baseline.get(
                (spec.supabase_table, str(row[key_column]))) != _row_digest(row)]
    return delta


def read_baseline(db_path: Path) -> dict[tuple[str, str], str] | None:
    with sqlite3.connect(db_path) as conn:
        if not _table_exists(conn, BASELINE_TABLE):
            return None
        baseline = {(row[0], row[1]): row[2] for row in conn.execute(f"SELECT * FROM {BASELINE_TABLE}")}
    if baseline.pop(("version", "1"), None) != BASELINE_VERSION:
        raise CanonicalNewsletterError("Unrecognized newsletter sync baseline")
    return baseline


def mark_synced(db_path: Path, raw_html_paths: dict[int, str] | None = None) -> None:
    """Record that Supabase now holds this SQLite state.

    Uploaded raw HTML locations are written back first so the new baseline equals
    what a fresh restore would produce; the next delta then contains only new work.
    """
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        for news_id, path in (raw_html_paths or {}).items():
            conn.execute("UPDATE news_document SET raw_html_path = ? WHERE news_id = ?", (path, news_id))
        _save_baseline(conn)
        conn.commit()


def prepare_source_registry_payload(sources_path: Path) -> list[dict[str, object]]:
    applied_at = now_utc_iso()
    return [
        {
            "source_code": source.source_code,
            "source_name": source.source_name,
            "source_kind": source.source_kind,
            "locator": source.locator,
            "publisher": source.publisher or None,
            "homepage_url": source.homepage_url or None,
            "article_url_regex": source.article_url_regex or None,
            "must_contain": ";".join(source.must_contain) or None,
            "allowed_publishers": ";".join(source.allowed_publishers) or None,
            "default_tags": ";".join(f"{tag_type}:{tag_value}" for tag_type, tag_value in source.default_tags) or None,
            "is_active": bool(source.is_active),
            "notes": source.notes or None,
            "updated_at": applied_at,
        }
        for source in load_sources(sources_path)
    ]


def _storage_object_key(news_id: object) -> str:
    return f"documents/{int(news_id)}.html"


def _storage_object_key_from_path(raw_html_path: object) -> str | None:
    prefix = f"supabase://{RAW_BUCKET}/"
    value = str(raw_html_path or "")
    if not value.startswith(prefix):
        return None
    object_key = value.removeprefix(prefix)
    if not object_key.startswith("documents/") or not object_key.endswith(".html"):
        return None
    return object_key


def _upload_raw_html(document: dict[str, object]) -> str:
    current = str(document.get("raw_html_path") or "")
    if not current:
        return ""
    if current.startswith(f"supabase://{RAW_BUCKET}/"):
        return current
    source_path = Path(current)
    if not source_path.is_file():
        raise CanonicalNewsletterError(f"Raw HTML file is missing for news_id={document.get('news_id')}: {source_path}")
    object_key = _storage_object_key(document["news_id"])
    encoded_key = quote(object_key, safe="/")
    _request(
        f"{_supabase_url()}/storage/v1/object/{RAW_BUCKET}/{encoded_key}",
        method="POST",
        body=source_path.read_bytes(),
        # Supabase Storage validates against the bucket's exact MIME allow-list.
        # Keep the charset out of this transport header; HTML is already UTF-8.
        headers={"Content-Type": "text/html", "x-upsert": "true"},
    )
    return f"supabase://{RAW_BUCKET}/{object_key}"


def _parse_utc_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        timestamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def purge_raw_html_cache(
    *,
    now_at: datetime | None = None,
    retention_days: int = RAW_HTML_CACHE_DAYS,
) -> dict[str, int]:
    """Expire private raw HTML without affecting article records or publishing.

    A cleanup failure is reported but never raises: raw HTML is a debugging
    cache, while the normalized article record remains the durable source.
    """
    if retention_days < 1:
        raise CanonicalNewsletterError("Raw HTML cache retention must be at least one day")
    current_time = (now_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current_time - timedelta(days=retention_days)
    result = {"raw_html_purged": 0, "raw_html_purge_failures": 0}
    try:
        # Only expired Storage references are needed; reading whole documents here
        # used to re-download every article body and raw payload after each sync.
        rows = _read_all(
            DOCUMENT_SPEC.supabase_table,
            select="news_id,raw_html_path,fetched_at",
            filters={
                "raw_html_path": f"like.supabase://{RAW_BUCKET}/*",
                "fetched_at": f"lt.{cutoff.isoformat()}",
            },
            order="news_id.asc",
        )
    except (CanonicalNewsletterError, OSError, ValueError) as exc:
        result["raw_html_purge_failures"] = 1
        print(f"WARN raw HTML cache listing failed: {exc}", file=sys.stderr)
        return result

    for document in rows:
        object_key = _storage_object_key_from_path(document.get("raw_html_path"))
        fetched_at = _parse_utc_timestamp(document.get("fetched_at"))
        if object_key is None or fetched_at is None or fetched_at >= cutoff:
            continue

        news_id = document.get("news_id")
        if not isinstance(news_id, int):
            result["raw_html_purge_failures"] += 1
            print(f"WARN raw HTML cache purge skipped: invalid news_id={news_id!r}", file=sys.stderr)
            continue
        try:
            _request(
                f"{_supabase_url()}/storage/v1/object/{RAW_BUCKET}/{quote(object_key, safe='/')}",
                method="DELETE",
            )
            _rest_request(
                DOCUMENT_SPEC.supabase_table,
                method="PATCH",
                query={"news_id": f"eq.{news_id}"},
                payload={"raw_html_path": None},
                prefer="return=minimal",
            )
            result["raw_html_purged"] += 1
        except (CanonicalNewsletterError, OSError, ValueError) as exc:
            result["raw_html_purge_failures"] += 1
            print(f"WARN raw HTML cache purge failed for news_id={news_id}: {exc}", file=sys.stderr)
    return result


def _upsert(spec: TableSpec, rows: list[dict[str, object]]) -> None:
    for batch in _batched(rows):
        _rest_request(
            spec.supabase_table,
            method="POST",
            query={"on_conflict": ",".join(spec.conflict_columns)},
            payload=batch,
            prefer="resolution=merge-duplicates,return=minimal",
        )


def apply_payload(
    payload: dict[str, list[dict[str, object]]],
    *,
    upload_raw_html: bool = True,
    purge_raw_html_cache_after_sync: bool = True,
) -> dict[str, int]:
    for spec in TABLES:
        if not isinstance(payload.get(spec.supabase_table), list):
            raise CanonicalNewsletterError(f"Canonical payload is missing {spec.supabase_table}")

    documents = [dict(row) for row in payload[DOCUMENT_SPEC.supabase_table]]
    raw_upload_count = 0
    uploaded_paths: dict[int, str] = {}
    if upload_raw_html:
        for document in documents:
            before = str(document.get("raw_html_path") or "")
            after = _upload_raw_html(document)
            if after and after != before:
                document["raw_html_path"] = after
                raw_upload_count += 1
                if isinstance(document.get("news_id"), int):
                    uploaded_paths[int(document["news_id"])] = after
    payload = {**payload, DOCUMENT_SPEC.supabase_table: documents}

    print("canonical_newsletter_sync_start=" + json.dumps(
        {table: len(rows) for table, rows in payload.items()}, sort_keys=True), flush=True)
    started_at = time.monotonic()
    publish_atomic(payload, model="canonical", request=_rest_request)
    print(f"canonical_newsletter_sync_committed_seconds={time.monotonic() - started_at:.3f}", flush=True)
    result = {
        "sources": len(payload[SOURCE_SPEC.supabase_table]),
        "runs": len(payload[RUN_SPEC.supabase_table]),
        "documents": len(documents),
        "tags": len(payload[TAG_SPEC.supabase_table]),
        "entity_links": len(payload[ENTITY_SPEC.supabase_table]),
        "raw_html_uploaded": raw_upload_count,
    }
    LAST_UPLOADED_RAW_HTML_PATHS.clear()
    LAST_UPLOADED_RAW_HTML_PATHS.update(uploaded_paths)
    if purge_raw_html_cache_after_sync:
        result.update(purge_raw_html_cache())
    return result


# news_id -> supabase:// raw HTML location from the most recent apply_payload call.
LAST_UPLOADED_RAW_HTML_PATHS: dict[int, str] = {}


def _sqlite_value(spec: TableSpec, column: str, value: object) -> object:
    if spec is SOURCE_SPEC and column == "is_active":
        return 1 if value else 0
    if spec is DOCUMENT_SPEC and column == "is_pe_relevant":
        return 1 if value else 0
    if spec is DOCUMENT_SPEC and column == "raw_payload":
        return json.dumps(value or {}, ensure_ascii=False)
    return value


def _restore_rows(conn: sqlite3.Connection, spec: TableSpec, rows: list[dict[str, object]]) -> None:
    if not rows:
        return
    target_columns = ["raw_payload_json" if column == "raw_payload" else column for column in spec.columns]
    quoted_columns = ", ".join(f'"{column}"' for column in target_columns)
    placeholders = ", ".join("?" for _ in target_columns)
    values = [tuple(_sqlite_value(spec, column, row.get(column)) for column in spec.columns) for row in rows]
    conn.executemany(
        f'INSERT INTO "{spec.sqlite_table}" ({quoted_columns}) VALUES ({placeholders})',
        values,
    )


def restore_canonical_db(db_path: Path) -> dict[str, int]:
    if db_path.exists():
        raise CanonicalNewsletterError(f"Refusing to overwrite existing SQLite database: {db_path}")
    # A stable primary-key order keeps offset pages from skipping or repeating rows.
    rows_by_table = {
        spec.supabase_table: _read_all(spec.supabase_table, order=f"{spec.conflict_columns[0]}.asc")
        for spec in TABLES
    }
    return write_canonical_db(db_path, rows_by_table)


def write_canonical_db(db_path: Path, rows_by_table: dict[str, list[dict[str, object]]]) -> dict[str, int]:
    if db_path.exists():
        raise CanonicalNewsletterError(f"Refusing to overwrite existing SQLite database: {db_path}")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(DEFAULT_SCHEMA.read_text(encoding="utf-8"))
        for spec in TABLES:
            _restore_rows(conn, spec, rows_by_table[spec.supabase_table])
        _save_baseline(conn)
        conn.commit()
    return {
        "sources": len(rows_by_table[SOURCE_SPEC.supabase_table]),
        "runs": len(rows_by_table[RUN_SPEC.supabase_table]),
        "documents": len(rows_by_table[DOCUMENT_SPEC.supabase_table]),
        "tags": len(rows_by_table[TAG_SPEC.supabase_table]),
        "entity_links": len(rows_by_table[ENTITY_SPEC.supabase_table]),
    }


# --- Incremental restore from a verified local copy ---------------------------
#
# A full restore downloads every document body (3,318 documents, ~63 MB per run
# in 12/2026) although a run changes about 60. Every canonical write either goes
# through publish_newsletter_sync, which upserts each changed document and
# replaces only that document's tags/links, or patches a document (raw HTML
# purge); the BEFORE UPDATE trigger stamps updated_at on both. So listing
# (news_id, updated_at) and the (id, news_id) pairs of tags/links tells exactly
# which documents differ from a local copy Supabase was synced from; only those
# are downloaded in full. Anything unexpected falls back to a full restore.
INCREMENTAL_FETCH_CHUNK = 100


class IncrementalRestoreMismatch(CanonicalNewsletterError):
    """The local copy cannot be trusted as a base; use a full restore."""


def _instant(value: object) -> str | None:
    parsed = _parse_utc_timestamp(value)
    return parsed.isoformat(timespec="microseconds") if parsed else None


def _fetch_by_news_ids(spec: TableSpec, news_ids: set[int]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    ordered = sorted(news_ids)
    for start in range(0, len(ordered), INCREMENTAL_FETCH_CHUNK):
        chunk = ",".join(str(news_id) for news_id in ordered[start:start + INCREMENTAL_FETCH_CHUNK])
        rows.extend(_read_all(
            spec.supabase_table,
            filters={"news_id": f"in.({chunk})"},
            order=f"{spec.conflict_columns[0]}.asc",
        ))
    return rows


def _read_only_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def _id_pairs(rows: list[dict[str, object]], id_column: str) -> dict[int, int]:
    return {int(row[id_column]): int(row["news_id"]) for row in rows}


def restore_canonical_db_from_baseline(db_path: Path, baseline_db: Path) -> dict[str, int | str]:
    """Rebuild the adapter from a local copy plus only the rows that changed remotely.

    The result equals a full restore: the same schema, the same remote row sets,
    and a fresh sync baseline. Raises IncrementalRestoreMismatch (and leaves no
    file) whenever the copy and Supabase disagree in a way the listing cannot
    explain, e.g. a document removed remotely.
    """
    if db_path.exists():
        raise CanonicalNewsletterError(f"Refusing to overwrite existing SQLite database: {db_path}")
    try:
        if not baseline_db.is_file() or read_baseline(baseline_db) is None:
            raise IncrementalRestoreMismatch("local copy has no sync baseline")
        with sqlite3.connect(_read_only_uri(baseline_db), uri=True) as base:
            local_docs = {int(r[0]): _instant(r[1]) for r in base.execute("SELECT news_id, updated_at FROM news_document")}
            local_tags = {int(r[0]): int(r[1]) for r in base.execute("SELECT tag_id, news_id FROM news_tag")}
            local_links = {int(r[0]): int(r[1]) for r in base.execute("SELECT link_id, news_id FROM news_entity_link")}
    except IncrementalRestoreMismatch:
        raise
    except (sqlite3.Error, CanonicalNewsletterError) as exc:
        raise IncrementalRestoreMismatch(f"local copy unreadable: {type(exc).__name__}") from None

    remote_docs = {
        int(row["news_id"]): _instant(row.get("updated_at"))
        for row in _read_all(DOCUMENT_SPEC.supabase_table, select="news_id,updated_at", order="news_id.asc")
    }
    remote_tags = _id_pairs(_read_all(TAG_SPEC.supabase_table, select="tag_id,news_id", order="tag_id.asc"), "tag_id")
    remote_links = _id_pairs(
        _read_all(ENTITY_SPEC.supabase_table, select="link_id,news_id", order="link_id.asc"), "link_id")
    if local_docs.keys() - remote_docs.keys():
        raise IncrementalRestoreMismatch("documents were removed remotely")

    changed = {news_id for news_id, stamp in remote_docs.items() if stamp is None or local_docs.get(news_id) != stamp}
    for local, remote in ((local_tags, remote_tags), (local_links, remote_links)):
        for row_id in local.keys() | remote.keys():
            if local.get(row_id) != remote.get(row_id):
                changed.update(news_id for news_id in (local.get(row_id), remote.get(row_id)) if news_id is not None)
    if changed - remote_docs.keys():
        raise IncrementalRestoreMismatch("links reference a document missing remotely")

    sources = _read_all(SOURCE_SPEC.supabase_table, order="source_code.asc")
    runs = _read_all(RUN_SPEC.supabase_table, order="run_id.asc")
    documents = _fetch_by_news_ids(DOCUMENT_SPEC, changed)
    tags = _fetch_by_news_ids(TAG_SPEC, changed)
    links = _fetch_by_news_ids(ENTITY_SPEC, changed)
    if {int(row["news_id"]) for row in documents} != changed:
        raise IncrementalRestoreMismatch("changed documents moved during restore")
    if (_id_pairs(tags, "tag_id") != {k: v for k, v in remote_tags.items() if v in changed}
            or _id_pairs(links, "link_id") != {k: v for k, v in remote_links.items() if v in changed}):
        raise IncrementalRestoreMismatch("links moved during restore")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sqlite3.connect(db_path.resolve().as_uri(), uri=True) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(DEFAULT_SCHEMA.read_text(encoding="utf-8"))
            conn.execute("ATTACH DATABASE ? AS base", (_read_only_uri(baseline_db),))
            conn.execute("CREATE TEMP TABLE changed_ids (news_id INTEGER PRIMARY KEY)")
            conn.executemany("INSERT INTO temp.changed_ids VALUES (?)", [(news_id,) for news_id in changed])
            _restore_rows(conn, SOURCE_SPEC, sources)
            _restore_rows(conn, RUN_SPEC, runs)
            for spec, fetched in ((DOCUMENT_SPEC, documents), (TAG_SPEC, tags), (ENTITY_SPEC, links)):
                columns = ", ".join(
                    f'"{"raw_payload_json" if column == "raw_payload" else column}"' for column in spec.columns)
                conn.execute(
                    f'INSERT INTO main."{spec.sqlite_table}" ({columns}) SELECT {columns} FROM base."{spec.sqlite_table}" '
                    "WHERE news_id NOT IN (SELECT news_id FROM temp.changed_ids)"
                )
                _restore_rows(conn, spec, fetched)
            conn.commit()
            conn.execute("DETACH DATABASE base")
            actual = {
                "documents": {int(r[0]) for r in conn.execute("SELECT news_id FROM news_document")},
                "tags": _id_pairs([dict(r) for r in conn.execute("SELECT tag_id, news_id FROM news_tag")], "tag_id"),
                "links": _id_pairs(
                    [dict(r) for r in conn.execute("SELECT link_id, news_id FROM news_entity_link")], "link_id"),
            }
            if (actual["documents"] != remote_docs.keys() or actual["tags"] != remote_tags
                    or actual["links"] != remote_links or conn.execute("PRAGMA foreign_key_check").fetchall()):
                raise IncrementalRestoreMismatch("rebuilt copy does not match Supabase")
            _save_baseline(conn)
            conn.commit()
    except (sqlite3.Error, IncrementalRestoreMismatch) as exc:
        db_path.unlink(missing_ok=True)
        if isinstance(exc, IncrementalRestoreMismatch):
            raise
        raise IncrementalRestoreMismatch(f"rebuild failed: {type(exc).__name__}") from None
    return {
        "mode": "incremental",
        "sources": len(sources),
        "runs": len(runs),
        "documents": len(remote_docs),
        "tags": len(remote_tags),
        "entity_links": len(remote_links),
        "refetched_documents": len(changed),
    }


def restore_canonical_db_preferring_baseline(db_path: Path, baseline_db: Path | None) -> dict[str, int | str]:
    """Incremental restore when a verified local copy exists, else (or on mismatch) a full one."""
    if baseline_db is not None:
        try:
            return restore_canonical_db_from_baseline(db_path, baseline_db)
        except IncrementalRestoreMismatch as exc:
            print(f"::warning::Incremental newsletter restore not used ({exc}); reading the full collection.", flush=True)
            db_path.unlink(missing_ok=True)
    return {"mode": "full", **restore_canonical_db(db_path)}


def _string_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def prepare_archive_bootstrap_payload(archive_path: Path) -> dict[str, list[dict[str, object]]]:
    """Seed an empty collection from the already published public archive.

    The archive cannot recover old raw HTML or review notes, but it preserves
    the published URL, source, classification, and GP/LP links. New collection
    runs then retain the full private record going forward.
    """
    raw = json.loads(archive_path.read_text(encoding="utf-8"))
    issues = raw.get("issues", raw) if isinstance(raw, dict) else raw
    if not isinstance(issues, list):
        raise CanonicalNewsletterError(f"Archive is not an issue list: {archive_path}")

    sources = [{
        "source_code": "legacy_public_archive",
        "source_name": "Published newsletter archive import",
        "source_kind": "archive_import",
        "locator": str(archive_path),
        "publisher": None,
        "homepage_url": None,
        "article_url_regex": None,
        "must_contain": None,
        "allowed_publishers": None,
        "default_tags": None,
        "is_active": False,
        "notes": "Initial import from the verified public newsletter archive",
        "created_at": "2026-09-03T00:00:00+00:00",
        "updated_at": "2026-09-03T00:00:00+00:00",
    }]
    runs: list[dict[str, object]] = []
    documents: list[dict[str, object]] = []
    tags: list[dict[str, object]] = []
    links: list[dict[str, object]] = []
    seen_urls: set[str] = set()
    news_id = 0
    tag_id = 0
    link_id = 0

    for issue in issues:
        if not isinstance(issue, dict):
            continue
        report_date = str(issue.get("reportDate") or issue.get("issue_date") or "").strip()
        if not report_date:
            continue
        run_id = f"public_archive_{report_date.replace('-', '')}"
        timestamp = f"{report_date}T00:00:00+00:00"
        articles = issue.get("articles")
        article_rows = articles if isinstance(articles, list) else []
        runs.append({
            "run_id": run_id,
            "run_date": report_date,
            "started_at": timestamp,
            "ended_at": timestamp,
            "status": "imported_public_archive",
            "discovered_count": len(article_rows),
            "fetched_count": len(article_rows),
            "inserted_count": len(article_rows),
            "relevant_count": len(article_rows),
            "notes": "Initial canonical import from public archive",
        })
        for article in article_rows:
            if not isinstance(article, dict):
                continue
            normalized_url = str(article.get("url") or article.get("normalizedUrl") or "").strip()
            title = str(article.get("title") or "").strip()
            if not normalized_url or not title or normalized_url in seen_urls:
                continue
            seen_urls.add(normalized_url)
            news_id += 1
            section = str(article.get("section") or "Market").strip() or "Market"
            sub_category = str(article.get("subCategory") or "").strip()
            summary_lines = _string_list(article.get("summaryLines"))
            summary_text = " ".join(summary_lines)
            published_at = str(article.get("publishedAt") or article.get("published_at") or "").strip() or None
            documents.append({
                "news_id": news_id,
                "run_id": run_id,
                "source_code": "legacy_public_archive",
                "source_url": normalized_url,
                "normalized_source_url": normalized_url,
                "source_domain": None,
                "publisher": str(article.get("source") or article.get("publisher") or "").strip() or None,
                "title": title,
                "published_at": published_at,
                "discovered_at": report_date,
                "fetched_at": None,
                "document_type": "article",
                "language_code": "ko",
                "raw_html_path": "",
                "meta_description": None,
                "excerpt_text": summary_text,
                "body_text": None,
                "content_hash": None,
                "relevance_score": 0,
                "relevance_label": "relevant",
                "comment_text": None,
                "review_status": "published_archive",
                "is_pe_relevant": True,
                "raw_payload": {"archive_issue_date": report_date},
                "created_at": timestamp,
                "updated_at": timestamp,
            })
            tag_id += 1
            tags.append({
                "tag_id": tag_id,
                "news_id": news_id,
                "tag_type": "section",
                "tag_value": section,
                "tag_source": "public_archive",
                "confidence": None,
                "created_at": timestamp,
            })
            if sub_category:
                tag_id += 1
                tags.append({
                    "tag_id": tag_id,
                    "news_id": news_id,
                    "tag_type": "topic",
                    "tag_value": sub_category,
                    "tag_source": "public_archive",
                    "confidence": None,
                    "created_at": timestamp,
                })
            for entity_type, field in (("GP", "gpNames"), ("LP", "lpNames")):
                for name in _string_list(article.get(field)):
                    link_id += 1
                    links.append({
                        "link_id": link_id,
                        "news_id": news_id,
                        "entity_type": entity_type,
                        "entity_ref": name,
                        "entity_name": name,
                        "matched_alias": "",
                        "match_field": "public_archive",
                        "link_source": "public_archive",
                        "confidence": None,
                        "created_at": timestamp,
                    })
    return {
        SOURCE_SPEC.supabase_table: sources,
        RUN_SPEC.supabase_table: runs,
        DOCUMENT_SPEC.supabase_table: documents,
        TAG_SPEC.supabase_table: tags,
        ENTITY_SPEC.supabase_table: links,
    }


def canonical_collection_is_empty() -> bool:
    rows = _rest_request(DOCUMENT_SPEC.supabase_table, query={"select": "news_id", "limit": "1"})
    if not isinstance(rows, list):
        raise CanonicalNewsletterError("Could not read canonical newsletter collection state")
    return not rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Restore or sync canonical newsletter collection data in Supabase")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--restore", action="store_true", help="Create a new temporary SQLite adapter from Supabase")
    mode.add_argument("--sync", action="store_true", help="Copy a completed SQLite adapter back to Supabase")
    mode.add_argument(
        "--bootstrap-archive",
        type=Path,
        help="Seed an empty canonical collection from the verified public archive once.",
    )
    mode.add_argument(
        "--sync-source-registry",
        action="store_true",
        help="Copy maintained source definitions into the canonical collection.",
    )
    parser.add_argument("--db", type=Path)
    parser.add_argument(
        "--baseline-db",
        type=Path,
        help="With --restore: a verified local copy Supabase was synced from; only changed rows are read.",
    )
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCES)
    parser.add_argument("--payload-out", type=Path, default=DEFAULT_PAYLOAD_OUT)
    parser.add_argument("--apply", action="store_true", help="Apply a sync payload to Supabase")
    parser.add_argument("--skip-raw-html-upload", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.restore:
            if args.db is None:
                raise CanonicalNewsletterError("--db is required with --restore")
            result = restore_canonical_db_preferring_baseline(args.db, args.baseline_db)
            print("canonical_newsletter_restore=" + json.dumps(result, ensure_ascii=False, sort_keys=True))
            print(io_stats_line())
            return 0

        if args.bootstrap_archive:
            if not canonical_collection_is_empty():
                print("canonical_newsletter_bootstrap=skipped_existing_collection")
                return 0
            payload = prepare_archive_bootstrap_payload(args.bootstrap_archive)
            args.payload_out.parent.mkdir(parents=True, exist_ok=True)
            args.payload_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"payload_out={args.payload_out}")
            if args.apply:
                result = apply_payload(
                    payload,
                    upload_raw_html=False,
                    purge_raw_html_cache_after_sync=False,
                )
                print("canonical_newsletter_bootstrap=" + json.dumps(result, ensure_ascii=False, sort_keys=True))
            else:
                print("canonical_newsletter_bootstrap=skipped --apply not set")
            return 0

        if args.sync_source_registry:
            sources = prepare_source_registry_payload(args.sources)
            if args.apply:
                _upsert(SOURCE_SPEC, sources)
                print("canonical_newsletter_source_registry=" + json.dumps({"sources": len(sources)}, ensure_ascii=False))
            else:
                print("canonical_newsletter_source_registry=skipped --apply not set")
            return 0

        if args.db is None:
            raise CanonicalNewsletterError("--db is required with --sync")
        payload = prepare_payload(args.db)
        args.payload_out.parent.mkdir(parents=True, exist_ok=True)
        args.payload_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"payload_out={args.payload_out}")
        if args.apply:
            result = apply_payload(payload, upload_raw_html=not args.skip_raw_html_upload)
            mark_synced(args.db, dict(LAST_UPLOADED_RAW_HTML_PATHS))
            print("canonical_newsletter_sync=" + json.dumps(result, ensure_ascii=False, sort_keys=True))
        else:
            print("canonical_newsletter_sync=skipped --apply not set")
    except SupabaseRestrictedError as exc:
        print(f"FAIL canonical newsletter sync: {exc}", file=sys.stderr)
        print("canonical_newsletter_status=supabase_restricted")
        print(io_stats_line())
        return EXIT_SUPABASE_RESTRICTED
    except (OSError, ValueError, sqlite3.Error, CanonicalNewsletterError) as exc:
        print(f"FAIL canonical newsletter sync: {exc}", file=sys.stderr)
        print(io_stats_line())
        return 1
    print(io_stats_line())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
