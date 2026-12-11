"""Last verified published GP snapshot, packaged with the deployment.

The runtime only reads a gzip JSON file written before deployment, so a
partial or failed live read can never replace it. The builder
(``python3 gp_last_good.py build``) reads every page of the currently
published snapshot with the public key, checks each page hash, and accepts the
set only when its content digest reproduces the snapshot id suffix written by
the GP publisher (``fss-<period>-<source sha12>-<content sha12>``). That proves
the copy is the complete published page set. The previous file is replaced
atomically, and only after that check passes.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

if __package__:
    from .gp_public_data import fetch_active_snapshot, fetch_snapshot_pages, is_public_page_name
else:
    from gp_public_data import fetch_active_snapshot, fetch_snapshot_pages, is_public_page_name

SCHEMA = "kpef-gp-last-good-v1"
CORE_PAGE_PATHS = ("market.html", "gps.html")
OPTIONAL_PAGE_PATHS = ("funds.html",)  # same order as the GP publisher
DEFAULT_PATH = Path(__file__).resolve().parent / "last_good" / "gp-public-last-good.json.gz"
_SNAPSHOT_ID_RE = re.compile(r"fss-[0-9a-z]+-[0-9a-f]{12}-([0-9a-f]{12})")
_CACHE: dict[str, object] = {"key": None, "snapshot": None}
_LOCK = RLock()


class GPLastGoodError(ValueError):
    pass


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def publication_order(names) -> list[str]:
    """The page order the GP publisher uses for the snapshot content digest."""
    names = set(names)
    gp = sorted(name for name in names if name.startswith("gp-"))
    person = sorted(name for name in names if name.startswith("person-"))
    return ([name for name in CORE_PAGE_PATHS if name in names]
            + [name for name in OPTIONAL_PAGE_PATHS if name in names] + gp + person)


def content_sha256(page_hashes: dict[str, str]) -> str:
    return _sha256("\n".join(f"{name}\0{page_hashes[name]}" for name in publication_order(page_hashes)))


def _check_complete(snapshot_id: str, digest: str) -> None:
    match = _SNAPSHOT_ID_RE.fullmatch(snapshot_id)
    if not match or match.group(1) != digest[:12]:
        raise GPLastGoodError("GP page set does not reproduce the published snapshot id; refusing a partial copy")


def build_snapshot(identity: dict[str, str], pages: dict[str, str], *, source: str) -> dict:
    snapshot_id = str(identity.get("snapshot_id") or "")
    if not snapshot_id:
        raise GPLastGoodError("GP snapshot id is missing")
    if any(not is_public_page_name(name) for name in pages):
        raise GPLastGoodError("Non-public GP page name")
    if any(name not in pages for name in CORE_PAGE_PATHS):
        raise GPLastGoodError("GP snapshot lacks market.html or gps.html")
    hashes = {name: _sha256(html) for name, html in pages.items() if isinstance(html, str) and html}
    if len(hashes) != len(pages):
        raise GPLastGoodError("Empty GP page")
    digest = content_sha256(hashes)
    _check_complete(snapshot_id, digest)
    return {
        "schema": SCHEMA,
        "service": "gp",
        "snapshot_id": snapshot_id,
        "reporting_period": str(identity.get("reporting_period") or ""),
        "as_of_date": str(identity.get("as_of_date") or ""),
        "source_sha256": str(identity.get("source_sha256") or ""),
        "published_at": str(identity.get("published_at") or "") or None,
        "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source,
        "page_count": len(pages),
        "content_sha256": digest,
        "pages": {name: {"sha256": hashes[name], "html": pages[name]} for name in publication_order(pages)},
    }


def verify_snapshot(snapshot: object) -> dict:
    if not isinstance(snapshot, dict) or snapshot.get("schema") != SCHEMA or snapshot.get("service") != "gp":
        raise GPLastGoodError("Unsupported GP last-good file")
    pages = snapshot.get("pages")
    if not isinstance(pages, dict) or any(name not in pages for name in CORE_PAGE_PATHS):
        raise GPLastGoodError("Incomplete GP last-good file")
    hashes = {}
    for name, entry in pages.items():
        html = entry.get("html") if isinstance(entry, dict) else None
        if not is_public_page_name(name) or not isinstance(html, str) or not html or _sha256(html) != entry.get("sha256"):
            raise GPLastGoodError(f"GP last-good page is invalid: {name}")
        hashes[name] = entry["sha256"]
    digest = content_sha256(hashes)
    if snapshot.get("page_count") != len(pages) or digest != snapshot.get("content_sha256"):
        raise GPLastGoodError("GP last-good content hash mismatch")
    _check_complete(str(snapshot.get("snapshot_id") or ""), digest)
    return snapshot


def read_snapshot(path: Path) -> dict:
    with gzip.open(path, "rb") as handle:
        return verify_snapshot(json.loads(handle.read().decode("utf-8")))


def snapshot_path() -> Path:
    return Path(os.environ.get("GP_LAST_GOOD_PATH") or DEFAULT_PATH)


def load_last_good() -> dict | None:
    """Return the packaged verified snapshot, or None when absent or invalid."""
    path = snapshot_path()
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _LOCK:
        if _CACHE["key"] != key:
            try:
                snapshot = read_snapshot(path)
            except (OSError, ValueError, UnicodeDecodeError, AttributeError):
                snapshot = None
            _CACHE.update(key=key, snapshot=snapshot)
        return _CACHE["snapshot"]


def describe(snapshot: dict | None) -> dict | None:
    if not snapshot:
        return None
    keys = ("snapshot_id", "content_sha256", "published_at", "verified_at", "reporting_period", "page_count")
    return {key: snapshot.get(key) for key in keys}


def write_snapshot(snapshot: dict, path: Path) -> None:
    verify_snapshot(snapshot)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".gp-last-good-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as handle:
            handle.write(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        read_snapshot(Path(temporary))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def build_from_public_read_model(identity_reader=fetch_active_snapshot, page_reader=fetch_snapshot_pages) -> dict:
    identity = identity_reader()
    pages = {name: html for name, html, _ in page_reader(identity["snapshot_id"])}
    if identity_reader()["snapshot_id"] != identity["snapshot_id"]:
        raise GPLastGoodError("GP publication changed while reading; retry later")
    return build_snapshot(identity, pages, source="public-read-model")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or check the packaged GP last verified public copy")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="write a new verified copy (keeps the existing file on any failure)")
    build.add_argument("--output", type=Path, default=DEFAULT_PATH)
    check = sub.add_parser("check")
    check.add_argument("--path", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            snapshot = read_snapshot(args.path)
        else:
            snapshot = build_from_public_read_model()
            write_snapshot(snapshot, args.output)
    except Exception as error:  # noqa: BLE001 - keep the previous file and report the class only
        print(f"FAIL GP last-good copy ({args.command}): {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps(describe(snapshot), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
