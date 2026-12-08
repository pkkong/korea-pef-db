"""Keep the previous good public context for GP profile builds (backlog E-5).

The GP publisher enriches profiles with two public inputs it does not own: the
LP public notice context and the published newsletter archive. When a read
fails, the build used to continue without them and silently dropped LP history
and related briefs from every profile. With ``--last-good PATH`` each hydrate
script now saves the validated input after a successful hydration and reuses
that saved copy when a later read fails or returns an empty or invalid payload.

The file holds only already-public payloads plus their SHA-256 and the time
they were read. It is replaced atomically and never by an empty payload.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

SCHEMA = "kpef-gp-context-last-good-v1"


class GPContextLastGoodError(ValueError):
    pass


def _digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def save(path: Path, kind: str, payload: object, *, item_count: int) -> dict[str, object]:
    if item_count <= 0:
        raise GPContextLastGoodError(f"Refusing to save an empty {kind} context")
    record = {
        "schema": SCHEMA,
        "kind": kind,
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "item_count": item_count,
        "payload_sha256": _digest(payload),
        "payload": payload,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{kind}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, sort_keys=True)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return describe(record)


def load(path: Path, kind: str, validate: Callable[[object], object]) -> tuple[object, dict[str, object]]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GPContextLastGoodError(f"No readable last-good {kind} context") from exc
    if not isinstance(record, dict) or record.get("schema") != SCHEMA or record.get("kind") != kind:
        raise GPContextLastGoodError(f"Unsupported last-good {kind} context")
    payload = record.get("payload")
    if _digest(payload) != record.get("payload_sha256"):
        raise GPContextLastGoodError(f"Last-good {kind} context hash mismatch")
    return validate(payload), describe(record)


def describe(record: dict[str, object]) -> dict[str, object]:
    return {key: record.get(key) for key in ("kind", "read_at", "item_count", "payload_sha256")}
