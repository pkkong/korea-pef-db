#!/usr/bin/env python3
"""Sealed private newsletter collection state, independent of Supabase.

Why: on 2026-12-08 Supabase refused every request (HTTP 402, egress quota).
The private collection database (SQLite adapter) only existed in a temporary
runner folder and in Supabase, so the daily brief could not be collected.

This module keeps the last *verified* collection state outside Supabase:

* ``seal``    after a run passed the normal quality checks, compact the SQLite
              adapter, drop runner-local raw HTML paths, gzip and encrypt it with
              AES-256-GCM. The key lives only in a GitHub Actions secret
              (``NEWSLETTER_STATE_SEAL_KEY``), never in Supabase, so the state can
              be opened while Supabase is down. The ciphertext may live on a
              public release; the small descriptor holds only sizes, hashes,
              dates and counts.
* ``choose``  pick the newest verified state that may seed a fallback run.
* ``open``    verify sizes/hashes/key and recreate the SQLite adapter.
* ``reconcile`` once Supabase answers again, push the pending delta only if
              every touched row is still exactly as it was when the state was
              taken (or already equals the sealed state). Anything else is a
              conflict and nothing is written.

The SQLite baseline table (see ``sync_newsletter_canonical_supabase``) records
what Supabase is known to hold. ``canonical_status`` is ``synced`` when the
run's delta was applied and the baseline refreshed, ``pending`` when the delta
still has to be applied. A pending state therefore carries its own sync queue.

No content, keys or article text is ever printed: only counts, sizes, hashes.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.newsletter.src import sync_newsletter_canonical_supabase as canonical  # noqa: E402

CODEC = "sqlite-gzip-aesgcm-v1"
MAGIC = b"KPNS1\n"
KEY_ENV = "NEWSLETTER_STATE_SEAL_KEY"
RELEASE_TAG = "newsletter-private-state"
MAX_RAW_BYTES = 512 * 1024 * 1024
MAX_STATE_AGE_DAYS = 3
STATUSES = {"synced", "pending"}
EXIT_NO_STATE = 2
EXIT_CONFLICT = 4
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RUN = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DESCRIPTOR_FIELDS = {
    "version", "codec", "key_id", "report_date", "canonical_status", "quality_verified",
    "source_run", "created_at", "raw_sha256", "raw_bytes", "blob_sha256", "blob_bytes",
    "asset_name", "documents", "max_news_id", "pending_rows",
}


class PrivateStateError(RuntimeError):
    """Sanitized failure; never contains row content or key material."""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_key(environ: dict[str, str] | None = None) -> bytes | None:
    value = (environ if environ is not None else os.environ).get(KEY_ENV, "").strip()
    if not value:
        return None
    try:
        key = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_" if ("-" in value or "_" in value) else None, validate=True)
    except (ValueError, TypeError):
        raise PrivateStateError(f"{KEY_ENV} is not base64") from None
    if len(key) != 32:
        raise PrivateStateError(f"{KEY_ENV} must decode to 32 bytes")
    return key


def key_id(key: bytes) -> str:
    return _sha(b"kpef-newsletter-state-key:" + key)[:16]


def _aad(asset_name: str, raw_sha: str, canonical_status: str) -> bytes:
    return f"kpef-newsletter-state:v1:{asset_name}:{raw_sha}:{canonical_status}".encode()


def _compact_copy(db_path: Path, target: Path) -> dict[str, int]:
    """Copy the adapter, forgetting runner-local raw HTML paths (a debug cache)."""
    if not db_path.is_file():
        raise PrivateStateError("collection database is missing")
    with sqlite3.connect(db_path) as source, sqlite3.connect(target) as copy:
        source.backup(copy)
    with sqlite3.connect(target) as copy:
        copy.execute(
            "UPDATE news_document SET raw_html_path = '' "
            "WHERE raw_html_path IS NOT NULL AND raw_html_path <> '' "
            "AND raw_html_path NOT LIKE 'supabase://%'"
        )
        documents, max_news_id = copy.execute("SELECT COUNT(*), COALESCE(MAX(news_id), 0) FROM news_document").fetchone()
        copy.commit()
    with sqlite3.connect(target) as copy:
        copy.execute("VACUUM")
    return {"documents": int(documents), "max_news_id": int(max_news_id)}


def _pending_rows(db_path: Path) -> dict[str, int]:
    payload = canonical.prepare_payload(db_path)
    return {table: len(rows) for table, rows in sorted(payload.items())}


def seal(
    db_path: Path,
    out_dir: Path,
    *,
    report_date: str,
    canonical_status: str,
    quality_verified: bool,
    source_run: str,
    key: bytes,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not _DATE.fullmatch(report_date):
        raise PrivateStateError("invalid report date")
    if canonical_status not in STATUSES:
        raise PrivateStateError("invalid canonical status")
    if not quality_verified:
        raise PrivateStateError("only a quality-verified collection state may be sealed")
    if not _RUN.fullmatch(source_run):
        raise PrivateStateError("invalid source run id")
    if canonical.read_baseline(db_path) is None:
        raise PrivateStateError("collection database has no sync baseline")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    pending = _pending_rows(db_path)
    if canonical_status == "synced" and any(pending.values()):
        raise PrivateStateError("state marked synced still has pending rows")
    with tempfile.TemporaryDirectory() as directory:
        copy_path = Path(directory) / "state.sqlite"
        counts = _compact_copy(db_path, copy_path)
        raw = copy_path.read_bytes()
    if len(raw) > MAX_RAW_BYTES:
        raise PrivateStateError("collection state exceeds size limit")
    raw_sha = _sha(raw)
    asset_name = f"state-{report_date}-{source_run}-{raw_sha[:16]}.bin"
    nonce = os.urandom(12)
    blob = MAGIC + nonce + AESGCM(key).encrypt(
        nonce, gzip.compress(raw, compresslevel=9, mtime=0),
        _aad(asset_name, raw_sha, canonical_status),
    )
    descriptor = {
        "version": 1,
        "codec": CODEC,
        "key_id": key_id(key),
        "report_date": report_date,
        "canonical_status": canonical_status,
        "quality_verified": True,
        "source_run": source_run,
        "created_at": (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds"),
        "raw_sha256": raw_sha,
        "raw_bytes": len(raw),
        "blob_sha256": _sha(blob),
        "blob_bytes": len(blob),
        "asset_name": asset_name,
        "documents": counts["documents"],
        "max_news_id": counts["max_news_id"],
        "pending_rows": pending,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / asset_name).write_bytes(blob)
    (out_dir / descriptor_name(asset_name)).write_text(json.dumps(descriptor, sort_keys=True) + "\n", encoding="utf-8")
    return descriptor


def descriptor_name(asset_name: str) -> str:
    return asset_name.removesuffix(".bin") + ".json"


def validate_descriptor(descriptor: object) -> dict[str, Any]:
    if not isinstance(descriptor, dict) or set(descriptor) != _DESCRIPTOR_FIELDS:
        raise PrivateStateError("descriptor fields do not match")
    if descriptor["version"] != 1 or descriptor["codec"] != CODEC or descriptor["quality_verified"] is not True:
        raise PrivateStateError("descriptor codec or verification mismatch")
    if descriptor["canonical_status"] not in STATUSES or not _DATE.fullmatch(str(descriptor["report_date"])):
        raise PrivateStateError("descriptor status or date invalid")
    name = str(descriptor["asset_name"])
    if not re.fullmatch(r"state-\d{4}-\d{2}-\d{2}-[A-Za-z0-9_-]{1,64}-[0-9a-f]{16}\.bin", name):
        raise PrivateStateError("descriptor asset name invalid")
    if not name.startswith(f"state-{descriptor['report_date']}-") or not name.endswith(f"-{descriptor['raw_sha256'][:16]}.bin"):
        raise PrivateStateError("descriptor asset name does not match its content")
    for field in ("raw_bytes", "blob_bytes", "documents", "max_news_id"):
        if type(descriptor[field]) is not int or descriptor[field] < 0:
            raise PrivateStateError(f"descriptor {field} invalid")
    return descriptor


def choose(descriptors: list[object], *, target_report_date: str, max_age_days: int = MAX_STATE_AGE_DAYS,
           include_stale_pending: bool = False) -> dict[str, Any]:
    """Newest verified state dated on or before the target date, recent enough.

    The same date is allowed: a correction rerun continues from the state the
    earlier run of that day left (it already holds that day's articles).
    """
    target = date.fromisoformat(target_report_date)
    usable: list[dict[str, Any]] = []
    for item in descriptors:
        try:
            descriptor = validate_descriptor(item)
        except PrivateStateError:
            continue
        age = (target - date.fromisoformat(descriptor["report_date"])).days
        pending_recovery = include_stale_pending and descriptor["canonical_status"] == "pending"
        if age >= 0 and (age <= max_age_days or pending_recovery):
            usable.append(descriptor)
    if not usable:
        raise PrivateStateError(f"no verified private state within {max_age_days} days of {target_report_date}")
    return max(usable, key=lambda d: (d["report_date"], d["created_at"]))


def open_state(blob: bytes, descriptor: dict[str, Any], key: bytes, out_db: Path) -> dict[str, int]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    descriptor = validate_descriptor(descriptor)
    if out_db.exists():
        raise PrivateStateError("refusing to overwrite an existing collection database")
    if len(blob) != descriptor["blob_bytes"] or _sha(blob) != descriptor["blob_sha256"]:
        raise PrivateStateError("sealed state checksum mismatch")
    if key_id(key) != descriptor["key_id"] or not blob.startswith(MAGIC):
        raise PrivateStateError("sealed state key or format mismatch")
    nonce, sealed = blob[len(MAGIC):len(MAGIC) + 12], blob[len(MAGIC) + 12:]
    try:
        compressed = AESGCM(key).decrypt(
            nonce, sealed, _aad(descriptor["asset_name"], descriptor["raw_sha256"], descriptor["canonical_status"]),
        )
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as handle:
            raw = handle.read(descriptor["raw_bytes"] + 1)
    except (InvalidTag, OSError, EOFError):
        raise PrivateStateError("sealed state decryption failed") from None
    if len(raw) != descriptor["raw_bytes"] or _sha(raw) != descriptor["raw_sha256"]:
        raise PrivateStateError("restored state checksum mismatch")
    out_db.parent.mkdir(parents=True, exist_ok=True)
    out_db.write_bytes(raw)
    with sqlite3.connect(out_db) as conn:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            out_db.unlink()
            raise PrivateStateError("restored state failed SQLite integrity check")
        documents = conn.execute("SELECT COUNT(*) FROM news_document").fetchone()[0]
    if documents != descriptor["documents"] or canonical.read_baseline(out_db) is None:
        out_db.unlink()
        raise PrivateStateError("restored state does not match its descriptor")
    return {"documents": int(documents), "pending_rows": sum(descriptor["pending_rows"].values())}


# ---------------------------------------------------------------- reconcile

def _in_list(values: list[object]) -> str:
    def quote(value: object) -> str:
        text = str(value).replace("\\", "\\\\").replace('"', '\\"')
        return f'"{text}"'
    return "in.(" + ",".join(quote(value) for value in values) + ")"


def _remote_rows(
    keys_by_table: dict[str, list[str]],
    read: Callable[..., list[dict[str, object]]],
) -> dict[str, list[dict[str, object]]]:
    rows: dict[str, list[dict[str, object]]] = {spec.supabase_table: [] for spec in canonical.TABLES}
    for spec in canonical.TABLES:
        keys = keys_by_table.get(spec.supabase_table) or []
        column = "news_id" if spec in (canonical.TAG_SPEC, canonical.ENTITY_SPEC) else spec.conflict_columns[0]
        for start in range(0, len(keys), 100):
            rows[spec.supabase_table].extend(read(
                spec.supabase_table,
                filters={column: _in_list(keys[start:start + 100])},
                order=f"{spec.conflict_columns[0]}.asc",
            ))
    return rows


def _entries_for_rows(rows_by_table: dict[str, list[dict[str, object]]]) -> dict[tuple[str, str], str]:
    """Digest remote rows exactly like a restore would see them."""
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(canonical.DEFAULT_SCHEMA.read_text(encoding="utf-8"))
        conn.execute("PRAGMA foreign_keys = OFF")
        for spec in canonical.TABLES:
            canonical._restore_rows(conn, spec, rows_by_table.get(spec.supabase_table) or [])
        payload = {spec.supabase_table: canonical._sqlite_rows(conn, spec) for spec in canonical.TABLES}
    return canonical._baseline_entries(payload)


def plan_reconcile(
    db_path: Path,
    *,
    read: Callable[..., list[dict[str, object]]] | None = None,
) -> dict[str, Any]:
    """Classify a pending state against Supabase: clean, already_applied or conflict."""
    read = read or canonical._read_all
    baseline = canonical.read_baseline(db_path)
    if baseline is None:
        raise PrivateStateError("collection database has no sync baseline")
    delta = canonical.prepare_payload(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        current = canonical._baseline_entries({spec.supabase_table: canonical._sqlite_rows(conn, spec) for spec in canonical.TABLES})

    touched: set[tuple[str, str]] = set()
    for spec in canonical.TABLES:
        for row in delta[spec.supabase_table]:
            key = str(row["news_id"]) if spec in (canonical.DOCUMENT_SPEC, canonical.TAG_SPEC, canonical.ENTITY_SPEC) else str(row[spec.conflict_columns[0]])
            touched.add((spec.supabase_table, key))
    changed_documents = {key for table, key in touched if table == canonical.DOCUMENT_SPEC.supabase_table}
    # Link groups of a changed document count even when they became empty.
    for table in (canonical.TAG_SPEC.supabase_table, canonical.ENTITY_SPEC.supabase_table):
        touched.update((table, key) for key in changed_documents)
    if not touched:
        return {"status": "nothing_pending", "touched": 0}

    keys_by_table: dict[str, list[str]] = {}
    for table, key in sorted(touched):
        keys_by_table.setdefault(table, []).append(key)
    remote_rows = _remote_rows(keys_by_table, read)
    remote = _entries_for_rows(remote_rows)

    # A document created during the outage elsewhere under another id would turn
    # this state's new row into a duplicate URL: that is a conflict too.
    new_documents = [row for row in delta[canonical.DOCUMENT_SPEC.supabase_table]
                     if (canonical.DOCUMENT_SPEC.supabase_table, str(row["news_id"])) not in baseline]
    urls = sorted({str(row["normalized_source_url"]) for row in new_documents})
    duplicate_urls = 0
    ids_by_url = {str(row["normalized_source_url"]): str(row["news_id"]) for row in new_documents}
    for start in range(0, len(urls), 50):
        for row in read(
            canonical.DOCUMENT_SPEC.supabase_table,
            select="news_id,normalized_source_url",
            filters={"normalized_source_url": _in_list(urls[start:start + 50])},
            order="news_id.asc",
        ):
            if str(row.get("news_id")) != ids_by_url.get(str(row.get("normalized_source_url"))):
                duplicate_urls += 1

    matches_baseline = all(remote.get(key) == baseline.get(key) for key in touched)
    matches_current = all(remote.get(key) == current.get(key) for key in touched)
    if duplicate_urls:
        status = "conflict"
    elif matches_baseline:
        status = "clean"
    elif matches_current:
        status = "already_applied"
    else:
        status = "conflict"
    return {
        "status": status,
        "touched": len(touched),
        "duplicate_urls": duplicate_urls,
        "pending_rows": {table: len(rows) for table, rows in sorted(delta.items())},
    }


def forget_runner_raw_paths(db_path: Path) -> int:
    """Runner-local raw HTML files do not survive the run; never store their paths."""
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            "UPDATE news_document SET raw_html_path = '' "
            "WHERE raw_html_path IS NOT NULL AND raw_html_path <> '' "
            "AND raw_html_path NOT LIKE 'supabase://%'"
        )
        conn.commit()
        return cursor.rowcount


def reconcile(db_path: Path, *, apply: bool, read: Callable[..., Any] | None = None,
              apply_payload: Callable[..., Any] | None = None) -> dict[str, Any]:
    if apply:
        forget_runner_raw_paths(db_path)
    plan = plan_reconcile(db_path, read=read)
    if plan["status"] == "clean" and apply:
        result = (apply_payload or canonical.apply_payload)(
            canonical.prepare_payload(db_path),
            upload_raw_html=False,
            purge_raw_html_cache_after_sync=False,
        )
        canonical.mark_synced(db_path)
        plan = {**plan, "applied": result}
    elif plan["status"] == "already_applied" and apply:
        canonical.mark_synced(db_path)
        plan = {**plan, "applied": "baseline_refreshed"}
    return plan


# ---------------------------------------------------------------------- CLI

def _require_key() -> bytes:
    key = load_key()
    if key is None:
        raise PrivateStateError(f"{KEY_ENV} is not configured")
    return key


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_seal = sub.add_parser("seal")
    p_seal.add_argument("--db", type=Path, required=True)
    p_seal.add_argument("--out-dir", type=Path, required=True)
    p_seal.add_argument("--report-date", required=True)
    p_seal.add_argument("--canonical-status", choices=sorted(STATUSES), required=True)
    p_seal.add_argument("--source-run", required=True)
    p_seal.add_argument("--quality-verified", action="store_true")
    p_choose = sub.add_parser("choose")
    p_choose.add_argument("--descriptor-dir", type=Path, required=True)
    p_choose.add_argument("--report-date", required=True)
    p_choose.add_argument("--max-age-days", type=int, default=MAX_STATE_AGE_DAYS)
    p_choose.add_argument("--include-stale-pending", action="store_true")
    p_open = sub.add_parser("open")
    p_open.add_argument("--blob", type=Path, required=True)
    p_open.add_argument("--descriptor", type=Path, required=True)
    p_open.add_argument("--db", type=Path, required=True)
    p_rec = sub.add_parser("reconcile")
    p_rec.add_argument("--db", type=Path, required=True)
    p_rec.add_argument("--apply", action="store_true")
    sub.add_parser("key-status")
    args = parser.parse_args(argv)

    try:
        if args.command == "key-status":
            key = load_key()
            print("newsletter_state_key=" + ("configured" if key else "missing"))
            return 0
        if args.command == "seal":
            descriptor = seal(args.db, args.out_dir, report_date=args.report_date,
                              canonical_status=args.canonical_status, quality_verified=args.quality_verified,
                              source_run=args.source_run, key=_require_key())
            print("newsletter_state_sealed=" + json.dumps(descriptor, sort_keys=True))
            return 0
        if args.command == "choose":
            descriptors = []
            for path in sorted(args.descriptor_dir.glob("state-*.json")):
                try:
                    descriptors.append(json.loads(path.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
            chosen = choose(
                descriptors, target_report_date=args.report_date, max_age_days=args.max_age_days,
                include_stale_pending=args.include_stale_pending,
            )
            print(chosen["asset_name"])
            return 0
        if args.command == "open":
            descriptor = json.loads(args.descriptor.read_text(encoding="utf-8"))
            result = open_state(args.blob.read_bytes(), descriptor, _require_key(), args.db)
            print("newsletter_state_opened=" + json.dumps({**result, "report_date": descriptor["report_date"],
                                                         "canonical_status": descriptor["canonical_status"]}, sort_keys=True))
            return 0
        if args.command == "reconcile":
            result = reconcile(args.db, apply=args.apply)
            print("newsletter_state_reconcile=" + json.dumps(result, sort_keys=True, default=str))
            print(canonical.io_stats_line())
            return EXIT_CONFLICT if result["status"] == "conflict" else 0
    except canonical.SupabaseRestrictedError:
        print("newsletter_state_status=supabase_restricted", file=sys.stderr)
        print(canonical.io_stats_line())
        return canonical.EXIT_SUPABASE_RESTRICTED
    except (PrivateStateError, canonical.CanonicalNewsletterError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"FAIL newsletter private state: {exc}", file=sys.stderr)
        return EXIT_NO_STATE if args.command == "choose" else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
