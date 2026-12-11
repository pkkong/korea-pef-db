"""GP serves the last verified published snapshot when Supabase reads fail."""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from services.gp.src import export_gp_last_good
from services.gp.web import app as web_app
from services.gp.web import gp_last_good, gp_public_data

ROOT = Path(__file__).resolve().parents[3]
ENV = {"SUPABASE_URL": "https://db.example", "SUPABASE_PUBLISHABLE_KEY": "public-test-key"}


def make_pages(tag: str) -> dict[str, str]:
    return {
        "market.html": f"<!doctype html><main>market {tag} 2025Q4</main>",
        "gps.html": f'<!doctype html><main>directory {tag} 2025Q4<a href="gp-1.html">GP</a></main>',
        "gp-1.html": f"<!doctype html><main>profile one {tag} 2025Q4</main>",
        "gp-10.html": f"<!doctype html><main>profile ten {tag} 2025Q4</main>",
        "person-7.html": f"<!doctype html><main>person {tag} 2025Q4</main>",
    }


def snapshot_id_for(pages: dict[str, str]) -> str:
    hashes = {name: hashlib.sha256(html.encode()).hexdigest() for name, html in pages.items()}
    return f"fss-2025q4-{'a' * 12}-{gp_last_good.content_sha256(hashes)[:12]}"


PAGES_A = make_pages("A")
ID_A = snapshot_id_for(PAGES_A)
PAGES_B = make_pages("B")
ID_B = snapshot_id_for(PAGES_B)


class FakeSupabase:
    """Routes the GP reader's REST calls; ``mode`` may be live, 402 or corrupt."""

    def __init__(self, snapshot_id: str, pages: dict[str, str], mode: str = "live") -> None:
        self.snapshot_id, self.pages, self.mode = snapshot_id, pages, mode
        self.calls: list[str] = []

    def __call__(self, request, timeout=None):
        url = urlsplit(request.full_url)
        table = url.path.rsplit("/", 1)[-1]
        self.calls.append(table)
        if self.mode == "402":
            raise HTTPError(request.full_url, 402, "Payment Required", {}, io.BytesIO(b'{"message":"exceed_egress_quota"}'))
        query = parse_qs(url.query)
        if table == "gp_public_snapshots":
            body = [{"snapshot_id": self.snapshot_id, "reporting_period": "2025Q4", "as_of_date": "2025-12-31",
                     "source_sha256": "a" * 64, "published_at": "2026-12-01T00:00:00+00:00"}]
        else:
            names = sorted(self.pages)
            if "page_path" in query:
                names = [name for name in names if f"eq.{name}" == query["page_path"][0]]
            else:
                offset, limit = int(query["offset"][0]), int(query["limit"][0])
                names = names[offset:offset + limit]
            body = []
            for name in names:
                html = self.pages[name]
                digest = hashlib.sha256(html.encode()).hexdigest()
                if self.mode == "corrupt":
                    html += "tampered"
                body.append({"page_path": name, "page_html": html, "content_sha256": digest})
        return io.BytesIO(json.dumps(body).encode())


def reset_runtime() -> None:
    web_app._GP_PAGE_CACHE.clear()
    web_app._GP_PAGE_CACHE.update({"snapshot_id": "", "pages": {}})
    web_app._GP_LIVE_STATE.update(retry_at=0.0, error=None)
    gp_last_good._CACHE.update(key=None, snapshot=None)


class GPLastGoodRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_runtime()
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "gp-public-last-good.json.gz"
        self.env = patch.dict(os.environ, {**ENV, "GP_LAST_GOOD_PATH": str(self.path), "GP_LIVE_RETRY_SECONDS": "30"})
        self.env.start()
        # Use the real reader end to end (another test module may stub it).
        self.reader = patch.object(web_app, "fetch_active_snapshot", gp_public_data.fetch_active_snapshot)
        self.reader.start()
        self.client = web_app.app.test_client()

    def tearDown(self) -> None:
        self.reader.stop()
        self.env.stop()
        self.directory.cleanup()
        reset_runtime()

    def package(self, snapshot_id: str = ID_A, pages: dict[str, str] = PAGES_A) -> dict:
        identity = {"snapshot_id": snapshot_id, "reporting_period": "2025Q4", "as_of_date": "2025-12-31",
                    "source_sha256": "a" * 64, "published_at": "2026-12-01T00:00:00+00:00"}
        snapshot = gp_last_good.build_snapshot(identity, pages, source="test")
        gp_last_good.write_snapshot(snapshot, self.path)
        return snapshot

    def test_live_read_without_copy_is_ok(self) -> None:
        fake = FakeSupabase(ID_B, PAGES_B)
        with patch.object(gp_public_data, "urlopen", side_effect=fake):
            response = self.client.get("/")
            health = self.client.get("/health.json").get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-GP-Data-Source"], "supabase-public-snapshot")
        self.assertIn("directory B", response.get_data(as_text=True))
        self.assertEqual((health["status"], health["served_from"], health["snapshot_id"]), ("ok", "live", ID_B))
        self.assertIsNone(health["last_good"])

    def test_402_serves_last_good_list_and_details_and_health_names_it(self) -> None:
        snapshot = self.package()
        fake = FakeSupabase(ID_B, PAGES_B, mode="402")
        with patch.object(gp_public_data, "urlopen", side_effect=fake):
            responses = [self.client.get(path) for path in ("/", "/market", "/gp-1.html", "/person-7.html")]
            missing = self.client.get("/gp-999.html")
            health = self.client.get("/health.json")
        for response in responses:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["X-GP-Data-Source"], "last-good-snapshot")
            self.assertEqual(response.headers["X-GP-Snapshot-Id"], ID_A)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("profile one A", responses[2].get_data(as_text=True))
        self.assertEqual(missing.status_code, 404)
        body = health.get_json()
        self.assertEqual(health.status_code, 200)
        self.assertEqual((body["status"], body["served_from"], body["data_source"]), ("degraded", "last_good", "last_good"))
        self.assertEqual(body["live_error"], "http_402")
        self.assertEqual(body["publication"]["snapshot_id"], ID_A)
        self.assertEqual(body["publication"]["content_sha256"], snapshot["content_sha256"])
        self.assertEqual(body["publication"]["published_at"], "2026-12-01T00:00:00+00:00")
        # After one failure live reads pause instead of repeating per request.
        self.assertLessEqual(len(fake.calls), 2)

    def test_402_without_copy_stays_503(self) -> None:
        with patch.object(gp_public_data, "urlopen", side_effect=FakeSupabase(ID_B, PAGES_B, mode="402")):
            self.assertEqual(self.client.get("/").status_code, 503)
            self.assertEqual(self.client.get("/gp-1.html").status_code, 503)
            health = self.client.get("/health.json")
        self.assertEqual(health.status_code, 503)
        self.assertEqual(health.get_json()["status"], "unavailable")

    def test_corrupt_live_page_does_not_replace_last_good(self) -> None:
        self.package()
        before = self.path.read_bytes()
        with patch.object(gp_public_data, "urlopen", side_effect=FakeSupabase(ID_B, PAGES_B, mode="corrupt")):
            response = self.client.get("/gp-1.html")
        self.assertEqual(response.headers["X-GP-Snapshot-Id"], ID_A)
        self.assertEqual(response.headers["X-GP-Data-Source"], "last-good-snapshot")
        self.assertEqual(self.path.read_bytes(), before)

    def test_same_snapshot_id_reuses_packaged_pages_without_page_reads(self) -> None:
        self.package()
        fake = FakeSupabase(ID_A, PAGES_A)
        with patch.object(gp_public_data, "urlopen", side_effect=fake):
            response = self.client.get("/")
            missing = self.client.get("/gp-999.html")
            health = self.client.get("/health.json").get_json()
        self.assertEqual(response.headers["X-GP-Data-Source"], "supabase-public-snapshot")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual((health["status"], health["snapshot_id"]), ("ok", ID_A))
        self.assertNotIn("gp_public_pages", fake.calls)

    def test_recovery_switches_to_newest_snapshot(self) -> None:
        self.package()
        clock = [1000.0]
        fake = FakeSupabase(ID_B, PAGES_B, mode="402")
        with patch.object(web_app.time, "time", lambda: clock[0]), patch.object(gp_public_data, "urlopen", side_effect=fake):
            self.assertEqual(self.client.get("/gp-1.html").headers["X-GP-Snapshot-Id"], ID_A)
            fake.mode = "live"
            self.assertEqual(self.client.get("/gp-1.html").headers["X-GP-Snapshot-Id"], ID_A)  # pause
            clock[0] += 31
            response = self.client.get("/gp-1.html")
            health = self.client.get("/health.json?refresh=1").get_json()
        self.assertEqual(response.headers["X-GP-Snapshot-Id"], ID_B)
        self.assertEqual(response.headers["X-GP-Data-Source"], "supabase-public-snapshot")
        self.assertIn("profile one B", response.get_data(as_text=True))
        self.assertEqual((health["status"], health["snapshot_id"], health["live_error"]), ("ok", ID_B, None))

    def test_memory_copy_is_reused_when_snapshot_id_is_unchanged(self) -> None:
        clock = [1000.0]
        fake = FakeSupabase(ID_B, PAGES_B)
        with patch.object(web_app.time, "time", lambda: clock[0]), patch.object(gp_public_data, "urlopen", side_effect=fake):
            self.client.get("/")
            clock[0] += 400
            fake.calls.clear()
            self.package()  # a packaged copy enables the id check
            self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(fake.calls, ["gp_public_snapshots"])

    def test_new_instance_serves_packaged_copy(self) -> None:
        self.package()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            for name in ("app.py", "index.py", "gp_public_data.py", "gp_last_good.py", "gp_fund_supplement.py", "navigation.py"):
                shutil.copy(ROOT / "services/gp/web" / name, target / name)
            shutil.copy(ROOT / "services/shared/web/service_assets.py", target / "service_assets.py")
            (target / "last_good").mkdir()
            shutil.copy(self.path, target / "last_good" / "gp-public-last-good.json.gz")
            code = f'''import io
from urllib.error import HTTPError
import gp_public_data
def refuse(*args, **kwargs):
    raise HTTPError("https://db.example", 402, "Payment Required", {{}}, io.BytesIO(b""))
gp_public_data.urlopen = refuse
import app
client = app.app.test_client()
for path in ("/", "/gp-10.html", "/person-7.html"):
    response = client.get(path)
    assert response.status_code == 200 and response.headers["X-GP-Snapshot-Id"] == "{ID_A}", (path, response.status_code)
assert client.get("/gp-999.html").status_code == 404
health = client.get("/health.json").get_json()
assert health["served_from"] == "last_good" and health["publication"]["snapshot_id"] == "{ID_A}", health
print("ok")
'''
            environment = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "GP_LAST_GOOD_PATH"}}
            dependency_root = Path(importlib.util.find_spec("flask").origin).resolve().parent.parent
            environment["PYTHONPATH"] = os.pathsep.join([str(target), str(dependency_root)])
            result = subprocess.run([sys.executable, "-c", code], cwd=target, env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class GPLastGoodBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "copy.json.gz"
        self.env = patch.dict(os.environ, ENV)
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.directory.cleanup()

    def test_complete_published_set_is_accepted(self) -> None:
        with patch.object(gp_public_data, "urlopen", side_effect=FakeSupabase(ID_A, PAGES_A)), \
                patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(gp_last_good.main(["build", "--output", str(self.path)]), 0)
        stored = gp_last_good.read_snapshot(self.path)
        self.assertEqual((stored["snapshot_id"], stored["page_count"]), (ID_A, 5))
        self.assertEqual(stored["published_at"], "2026-12-01T00:00:00+00:00")

    def test_partial_or_failed_read_keeps_existing_copy(self) -> None:
        with patch.object(gp_public_data, "urlopen", side_effect=FakeSupabase(ID_A, PAGES_A)), \
                patch("sys.stdout", new_callable=io.StringIO):
            gp_last_good.main(["build", "--output", str(self.path)])
        before = self.path.read_bytes()
        partial = {name: html for name, html in PAGES_B.items() if name != "gp-10.html"}
        for fake in (FakeSupabase(ID_B, partial), FakeSupabase(ID_B, PAGES_B, mode="402"), FakeSupabase(ID_B, PAGES_B, mode="corrupt")):
            with self.subTest(mode=fake.mode, pages=len(fake.pages)), patch.object(gp_public_data, "urlopen", side_effect=fake), \
                    patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(gp_last_good.main(["build", "--output", str(self.path)]), 1)
                self.assertNotIn("public-test-key", stderr.getvalue())
            self.assertEqual(self.path.read_bytes(), before)

    def test_tampered_file_is_rejected(self) -> None:
        identity = {"snapshot_id": ID_A}
        gp_last_good.write_snapshot(gp_last_good.build_snapshot(identity, PAGES_A, source="test"), self.path)
        with gzip.open(self.path, "rb") as handle:
            stored = json.loads(handle.read())
        del stored["pages"]["gp-10.html"]
        stored["page_count"] = 4
        hashes = {name: entry["sha256"] for name, entry in stored["pages"].items()}
        stored["content_sha256"] = gp_last_good.content_sha256(hashes)
        with self.assertRaises(gp_last_good.GPLastGoodError):
            gp_last_good.verify_snapshot(stored)


class GPRecoveryExportTests(unittest.TestCase):
    def make_connection(self, *, pages=None, altered_hash=False):
        connection = MagicMock()
        identities = MagicMock()
        identities.fetchall.return_value = [
            (ID_A, "2025Q4", date(2025, 12, 31), "a" * 64, datetime(2026, 12, 7, tzinfo=timezone.utc))
        ]
        page_rows = [
            (name, html, hashlib.sha256(html.encode()).hexdigest())
            for name, html in (pages if pages is not None else PAGES_A).items()
        ]
        if altered_hash:
            name, html, digest = page_rows[-1]
            page_rows[-1] = (name, html + " changed", digest)
        volume = MagicMock()
        volume.fetchone.return_value = (len(page_rows), 1024)
        connection.execute.side_effect = [None, None, None, identities, volume, page_rows]
        return connection

    def test_sql_export_reads_only_one_published_snapshot_and_checks_its_pages(self):
        connection = self.make_connection()

        snapshot = export_gp_last_good.read_public_snapshot(connection)

        self.assertEqual(snapshot["snapshot_id"], ID_A)
        self.assertEqual(set(snapshot["pages"]), set(PAGES_A))
        calls = connection.execute.call_args_list
        self.assertEqual(calls[0].args, ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",))
        self.assertIn("status = 'published'", calls[3].args[0])
        for call in calls[4:]:
            self.assertIn("WHERE snapshot_id = %s", call.args[0])
            self.assertEqual(call.args[1], (ID_A,))

    def test_sql_export_rejects_incomplete_snapshot_and_bad_page_checksum(self):
        partial = {name: html for name, html in PAGES_A.items() if name != "gp-10.html"}
        cases = (
            (self.make_connection(pages=partial), "published snapshot id"),
            (self.make_connection(altered_hash=True), "hash mismatch"),
        )
        for connection, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(gp_last_good.GPLastGoodError, message):
                export_gp_last_good.read_public_snapshot(connection)


if __name__ == "__main__":
    unittest.main()
