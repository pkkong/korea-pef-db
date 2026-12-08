#!/usr/bin/env python3
"""Supabase outage (HTTP 402) reproduction and sealed private state checks.

No network: Supabase is a fake in-memory store; urlopen is patched.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import gzip
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.newsletter.src import newsletter_private_state as state  # noqa: E402
from services.newsletter.src import sync_newsletter_canonical_supabase as canonical  # noqa: E402
from services.newsletter.tests.test_canonical_supabase import seed_database  # noqa: E402

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
RESTRICTED_BODY = json.dumps({
    "message": "Service for this project is restricted due to the following violations: exceed_egress_quota.",
}).encode()
ENV = {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "test-key"}


# ------------------------------------------------------------------ helpers

class FakeSupabase:
    """Rows as Supabase returns them, keyed by table and primary key."""

    def __init__(self, payload: dict[str, list[dict[str, object]]]) -> None:
        self.rows = {spec.supabase_table: {str(row[spec.conflict_columns[0]]): copy.deepcopy(row)
                                           for row in payload.get(spec.supabase_table, [])}
                     for spec in canonical.TABLES}
        self.applied: list[dict[str, int]] = []

    def read(self, table: str, *, select: str | None = None, filters: dict[str, str] | None = None,
             order: str | None = None) -> list[dict[str, object]]:
        rows = list(self.rows[table].values())
        for column, expression in (filters or {}).items():
            match = re.fullmatch(r"in\.\((.*)\)", expression)
            assert match, expression
            wanted = set(json.loads("[" + match.group(1) + "]"))
            rows = [row for row in rows if str(row.get(column)) in wanted]
        if select:
            rows = [{key: row.get(key) for key in select.split(",")} for row in rows]
        return copy.deepcopy(rows)

    def apply(self, payload: dict[str, list[dict[str, object]]], **_: object) -> dict[str, int]:
        changed = {row["news_id"] for row in payload[canonical.DOCUMENT_SPEC.supabase_table]}
        for spec in canonical.TABLES:
            if spec in (canonical.TAG_SPEC, canonical.ENTITY_SPEC):
                # The publish RPC replaces all links of a changed document.
                self.rows[spec.supabase_table] = {key: row for key, row in self.rows[spec.supabase_table].items()
                                                  if row["news_id"] not in changed}
            for row in payload[spec.supabase_table]:
                self.rows[spec.supabase_table][str(row[spec.conflict_columns[0]])] = copy.deepcopy(row)
        counts = {table: len(rows) for table, rows in payload.items()}
        self.applied.append(counts)
        return counts


def restricted_urlopen(calls: list[str]):
    def fake(request, timeout=60):  # noqa: ANN001
        calls.append(request.full_url)
        raise HTTPError(request.full_url, 402, "Payment Required", Message(), io.BytesIO(RESTRICTED_BODY))
    return fake


def restore_from(fake: FakeSupabase, db_path: Path) -> None:
    with patch.object(canonical, "_read_all", side_effect=lambda table, **kw: fake.read(table, **kw)):
        canonical.restore_canonical_db(db_path)


def add_article(db_path: Path, news_id: int, url: str, *, run_id: str = "run-2") -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO news_run(run_id, run_date, started_at, status) VALUES (?, '2026-12-08', '2026-12-08T00:05:00+00:00', 'completed')", (run_id,))
        conn.execute(
            "INSERT INTO news_document(news_id, run_id, source_code, source_url, normalized_source_url, title, discovered_at, is_pe_relevant, raw_payload_json, raw_html_path) "
            "VALUES (?, ?, 'sample', ?, ?, '새 기사', '2026-12-08', 1, '{}', '/tmp/runner/raw/x.html')",
            (news_id, run_id, url, url),
        )
        conn.execute("INSERT INTO news_tag(tag_id, news_id, tag_type, tag_value, tag_source) VALUES (?, ?, 'section', 'GP', 'taxonomy')",
                     (news_id * 10, news_id))


@contextlib.contextmanager
def workspace():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        original = root / "original.sqlite"
        seed_database(original)
        fake = FakeSupabase(canonical.prepare_payload(original))
        yield root, fake


# ------------------------------------------------- 402 reproduction (before)

def test_restore_402_stops_at_once_without_creating_a_database() -> None:
    calls: list[str] = []
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, ENV), \
            patch.object(canonical, "urlopen", restricted_urlopen(calls)), patch.object(canonical.time, "sleep") as sleep:
        db_path = Path(directory) / "daily_news.sqlite"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = canonical.main(["--restore", "--db", str(db_path)])
        assert status == canonical.EXIT_SUPABASE_RESTRICTED
        assert not db_path.exists()
    assert len(calls) == 1, "a project restriction must not be retried"
    sleep.assert_not_called()
    assert "canonical_newsletter_status=supabase_restricted" in out.getvalue()


def test_source_registry_402_is_the_first_reported_failure() -> None:
    calls: list[str] = []
    with patch.dict(os.environ, ENV), patch.object(canonical, "urlopen", restricted_urlopen(calls)), \
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
        status = canonical.main(["--sync-source-registry", "--apply"])
    assert status == canonical.EXIT_SUPABASE_RESTRICTED
    assert "newsletter_canonical_sources" in err.getvalue()
    assert "exceed_egress_quota" in err.getvalue()


# -------------------------------------------------- 402 reproduction (after)

def test_sync_402_after_collection_keeps_the_delta_pending() -> None:
    with workspace() as (root, fake), patch.dict(os.environ, ENV):
        db_path = root / "daily_news.sqlite"
        restore_from(fake, db_path)
        add_article(db_path, 42, "https://example.com/b")
        calls: list[str] = []
        with patch.object(canonical, "urlopen", restricted_urlopen(calls)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = canonical.main(["--sync", "--apply", "--skip-raw-html-upload", "--db", str(db_path),
                                     "--payload-out", str(root / "payload.json")])
        assert status == canonical.EXIT_SUPABASE_RESTRICTED
        pending = canonical.prepare_payload(db_path)
        assert [row["news_id"] for row in pending[canonical.DOCUMENT_SPEC.supabase_table]] == [42]
        assert json.loads((root / "payload.json").read_text())[canonical.DOCUMENT_SPEC.supabase_table][0]["news_id"] == 42


def test_successful_sync_refreshes_the_baseline_and_raw_paths() -> None:
    with workspace() as (root, fake):
        db_path = root / "daily_news.sqlite"
        restore_from(fake, db_path)
        add_article(db_path, 42, "https://example.com/b")
        fake.apply(canonical.prepare_payload(db_path))
        canonical.mark_synced(db_path, {42: "supabase://newsletter-raw/documents/42.html"})
        assert all(not rows for rows in canonical.prepare_payload(db_path).values())
        with sqlite3.connect(db_path) as conn:
            assert conn.execute("SELECT raw_html_path FROM news_document WHERE news_id = 42").fetchone()[0] \
                == "supabase://newsletter-raw/documents/42.html"


def test_gzip_responses_are_decoded_and_counted() -> None:
    body = json.dumps([{"news_id": 1}]).encode()

    class Response(io.BytesIO):
        headers = {"Content-Encoding": "gzip"}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    seen: list[dict[str, str]] = []

    def fake(request, timeout=60):  # noqa: ANN001
        seen.append(dict(request.header_items()))
        return Response(gzip.compress(body))

    before = dict(canonical.IO_STATS)
    with patch.dict(os.environ, ENV), patch.object(canonical, "urlopen", fake):
        assert canonical._request("https://example.supabase.co/rest/v1/x", method="GET") == [{"news_id": 1}]
    assert seen[0]["Accept-encoding"] == "gzip"
    assert canonical.IO_STATS["response_bytes"] - before["response_bytes"] == len(body)
    assert canonical.IO_STATS["response_wire_bytes"] - before["response_wire_bytes"] == len(gzip.compress(body))
    assert "news_id" not in canonical.io_stats_line()


def test_restore_reads_pages_in_primary_key_order() -> None:
    with workspace() as (root, fake):
        orders: list[str | None] = []

        def read(table, **kw):  # noqa: ANN001
            orders.append(kw.get("order"))
            return fake.read(table, **kw)

        with patch.object(canonical, "_read_all", side_effect=read):
            canonical.restore_canonical_db(root / "restored.sqlite")
    assert orders == ["source_code.asc", "run_id.asc", "news_id.asc", "tag_id.asc", "link_id.asc"]


# ------------------------------------------------------------- seal / open

def sealed(root: Path, fake: FakeSupabase, *, status: str, report_date: str = "2026-12-07") -> tuple[Path, dict]:
    db_path = root / f"seal-src-{report_date}-{status}.sqlite"
    restore_from(fake, db_path)
    if status == "pending":
        add_article(db_path, 42, "https://example.com/b")
    descriptor = state.seal(db_path, root / "state", report_date=report_date, canonical_status=status,
                            quality_verified=True, source_run="123-1", key=KEY)
    return root / "state" / descriptor["asset_name"], descriptor


def test_seal_open_round_trip_keeps_pending_queue_without_runner_paths() -> None:
    with workspace() as (root, fake):
        blob_path, descriptor = sealed(root, fake, status="pending")
        assert descriptor["pending_rows"][canonical.DOCUMENT_SPEC.supabase_table] == 1
        assert b"\xec\x83\x88 \xea\xb8\xb0\xec\x82\xac" not in blob_path.read_bytes()  # '새 기사' not in plaintext
        assert set(json.loads((root / "state" / state.descriptor_name(descriptor["asset_name"])).read_text())) == state._DESCRIPTOR_FIELDS
        opened = root / "opened.sqlite"
        result = state.open_state(blob_path.read_bytes(), descriptor, KEY, opened)
        assert result == {"documents": 2, "pending_rows": sum(descriptor["pending_rows"].values())}
        pending = canonical.prepare_payload(opened)
        assert [row["news_id"] for row in pending[canonical.DOCUMENT_SPEC.supabase_table]] == [42]
        assert pending[canonical.DOCUMENT_SPEC.supabase_table][0]["raw_html_path"] == ""


def test_open_rejects_wrong_key_tampering_and_overwrite() -> None:
    with workspace() as (root, fake):
        blob_path, descriptor = sealed(root, fake, status="synced")
        blob = blob_path.read_bytes()
        for bad_blob, bad_key, message in (
            (blob, OTHER_KEY, "key or format"),
            (blob[:-1] + bytes([blob[-1] ^ 1]), KEY, "checksum"),
        ):
            try:
                state.open_state(bad_blob, descriptor, bad_key, root / "x.sqlite")
            except state.PrivateStateError as exc:
                assert message in str(exc)
            else:
                raise AssertionError("tampered state opened")
            assert not (root / "x.sqlite").exists()
        forged = {**descriptor, "blob_sha256": state._sha(blob[:-1] + b"x")}
        try:
            state.open_state(blob[:-1] + b"x", forged, KEY, root / "x.sqlite")
        except state.PrivateStateError as exc:
            assert "decryption failed" in str(exc)
        else:
            raise AssertionError("forged descriptor accepted")
        changed_status = "synced" if descriptor["canonical_status"] == "pending" else "pending"
        try:
            state.open_state(blob, {**descriptor, "canonical_status": changed_status}, KEY, root / "x.sqlite")
        except state.PrivateStateError as exc:
            assert "decryption failed" in str(exc)
        else:
            raise AssertionError("unauthenticated status change accepted")
        (root / "exists.sqlite").write_bytes(b"")
        try:
            state.open_state(blob, descriptor, KEY, root / "exists.sqlite")
        except state.PrivateStateError as exc:
            assert "overwrite" in str(exc)
        else:
            raise AssertionError("existing database overwritten")


def test_only_verified_consistent_states_are_sealed() -> None:
    with workspace() as (root, fake):
        db_path = root / "db.sqlite"
        restore_from(fake, db_path)
        add_article(db_path, 42, "https://example.com/b")
        for kwargs, message in (
            ({"quality_verified": False, "canonical_status": "pending"}, "quality-verified"),
            ({"quality_verified": True, "canonical_status": "synced"}, "still has pending"),
        ):
            try:
                state.seal(db_path, root / "out", report_date="2026-12-08", source_run="1-1", key=KEY, **kwargs)
            except state.PrivateStateError as exc:
                assert message in str(exc)
            else:
                raise AssertionError("inconsistent state sealed")
        assert not list((root / "out").glob("*")) if (root / "out").exists() else True


def test_choose_takes_newest_recent_verified_state() -> None:
    def descriptor(day: str, created: str = "2026-12-01T00:00:00+00:00", **extra: object) -> dict:
        value = {field: 0 for field in state._DESCRIPTOR_FIELDS}
        value.update(version=1, codec=state.CODEC, key_id="k", report_date=day, canonical_status="synced",
                     quality_verified=True, source_run="1-1", created_at=created, raw_sha256="a" * 64,
                     blob_sha256="b" * 64, asset_name=f"state-{day}-1-1-{'a' * 16}.bin", pending_rows={})
        value.update(extra)
        return value

    states = [descriptor("2026-12-04"), descriptor("2026-12-07"), descriptor("2026-12-06"),
              descriptor("2026-12-09"), descriptor("2026-12-07", quality_verified=False), {"bad": True}]
    assert state.choose(states, target_report_date="2026-12-08")["report_date"] == "2026-12-07"
    # Same-date correction run reuses the state of the earlier run that day.
    same_day = [descriptor("2026-12-08", created="2026-12-08T00:10:00+00:00"),
                descriptor("2026-12-08", created="2026-12-08T03:10:00+00:00")]
    assert state.choose(same_day, target_report_date="2026-12-08")["created_at"].startswith("2026-12-08T03")
    try:
        state.choose([descriptor("2026-12-01")], target_report_date="2026-12-08")
    except state.PrivateStateError:
        pass
    else:
        raise AssertionError("stale state accepted")
    stale_pending = descriptor("2026-12-01", canonical_status="pending")
    assert state.choose(
        [stale_pending], target_report_date="2026-12-08", include_stale_pending=True,
    ) == stale_pending


# ---------------------------------------------------------------- reconcile

def pending_state(root: Path, fake: FakeSupabase) -> Path:
    blob_path, descriptor = sealed(root, fake, status="pending")
    opened = root / "pending.sqlite"
    state.open_state(blob_path.read_bytes(), descriptor, KEY, opened)
    return opened


def test_reconcile_applies_pending_once_and_is_idempotent() -> None:
    with workspace() as (root, fake):
        db_path = pending_state(root, fake)
        first = state.reconcile(db_path, apply=True, read=fake.read, apply_payload=fake.apply)
        assert first["status"] == "clean"
        assert fake.applied[-1][canonical.DOCUMENT_SPEC.supabase_table] == 1
        snapshot = copy.deepcopy(fake.rows)
        second = state.reconcile(db_path, apply=True, read=fake.read, apply_payload=fake.apply)
        assert second["status"] == "nothing_pending"
        assert fake.rows == snapshot and len(fake.applied) == 1


def test_reconcile_recognizes_an_already_applied_retry() -> None:
    with workspace() as (root, fake):
        db_path = pending_state(root, fake)
        # The previous attempt committed in Supabase but the runner died before
        # recording it (e.g. the RPC receipt was lost).
        fake.apply(canonical.prepare_payload(db_path))
        result = state.reconcile(db_path, apply=True, read=fake.read, apply_payload=fake.apply)
        assert result["status"] == "already_applied"
        assert len(fake.applied) == 1
        assert all(not rows for rows in canonical.prepare_payload(db_path).values())


def test_reconcile_detects_concurrent_edits_and_id_collisions() -> None:
    cases = {
        "edited_existing_tag": lambda fake: fake.rows[canonical.TAG_SPEC.supabase_table]["7"].update(tag_value="LP"),
        "same_id_other_article": lambda fake: fake.rows[canonical.DOCUMENT_SPEC.supabase_table].update(
            {"42": {**fake.rows[canonical.DOCUMENT_SPEC.supabase_table]["41"], "news_id": 42,
                    "normalized_source_url": "https://example.com/other"}}),
        "same_url_other_id": lambda fake: fake.rows[canonical.DOCUMENT_SPEC.supabase_table].update(
            {"99": {**fake.rows[canonical.DOCUMENT_SPEC.supabase_table]["41"], "news_id": 99,
                    "normalized_source_url": "https://example.com/b"}}),
    }
    for name, mutate in cases.items():
        with workspace() as (root, fake):
            db_path = pending_state(root, fake)
            if name == "edited_existing_tag":
                # The pending state itself also changed article 41, so its tags are touched.
                with sqlite3.connect(db_path) as conn:
                    conn.execute("UPDATE news_document SET title = '정정 제목' WHERE news_id = 41")
            mutate(fake)
            before = copy.deepcopy(fake.rows)
            result = state.reconcile(db_path, apply=True, read=fake.read, apply_payload=fake.apply)
            assert result["status"] == "conflict", name
            assert fake.rows == before and not fake.applied, name
            assert any(canonical.prepare_payload(db_path).values()), name


def test_reconcile_ignores_postgres_spelling_of_the_same_values() -> None:
    with workspace() as (root, fake):
        db_path = pending_state(root, fake)
        document = fake.rows[canonical.DOCUMENT_SPEC.supabase_table]["41"]
        document["relevance_score"] = 0.0 if not document.get("relevance_score") else float(document["relevance_score"])
        for table in fake.rows.values():
            for row in table.values():
                for column in ("created_at", "updated_at", "started_at"):
                    if isinstance(row.get(column), str) and row[column].endswith("+00:00"):
                        row[column] = row[column].replace("+00:00", ".000000Z")
        assert state.plan_reconcile(db_path, read=fake.read)["status"] == "clean"


def test_fallback_day_sync_never_stores_runner_raw_paths() -> None:
    with workspace() as (root, fake):
        db_path = root / "fallback.sqlite"
        restore_from(fake, db_path)
        add_article(db_path, 42, "https://example.com/b")  # collected today with a runner-local raw file
        result = state.reconcile(db_path, apply=True, read=fake.read, apply_payload=fake.apply)
        assert result["status"] == "clean"
        assert fake.rows[canonical.DOCUMENT_SPEC.supabase_table]["42"]["raw_html_path"] == ""
        assert all(not rows for rows in canonical.prepare_payload(db_path).values())


def test_cli_seal_choose_open_with_environment_key() -> None:
    with workspace() as (root, fake):
        db_path = root / "db.sqlite"
        restore_from(fake, db_path)
        env = {state.KEY_ENV: base64.b64encode(KEY).decode()}
        with patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()) as out:
            assert state.main(["seal", "--db", str(db_path), "--out-dir", str(root / "s"), "--report-date", "2026-12-07",
                               "--canonical-status", "synced", "--source-run", "9-1", "--quality-verified"]) == 0
            assert state.main(["choose", "--descriptor-dir", str(root / "s"), "--report-date", "2026-12-08"]) == 0
        name = out.getvalue().strip().splitlines()[-1]
        assert name.startswith("state-2026-12-07-9-1-") and "테스트" not in out.getvalue()
        with patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            assert state.main(["open", "--blob", str(root / "s" / name), "--descriptor",
                               str(root / "s" / state.descriptor_name(name)), "--db", str(root / "o.sqlite")]) == 0
        with patch.dict(os.environ, {state.KEY_ENV: ""}), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            assert state.main(["choose", "--descriptor-dir", str(root / "empty"), "--report-date", "2026-12-08"]) == state.EXIT_NO_STATE


if __name__ == "__main__":
    import unittest

    module = sys.modules[__name__]
    suite = unittest.TestSuite(unittest.FunctionTestCase(getattr(module, name))
                               for name in sorted(dir(module)) if name.startswith("test_"))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
