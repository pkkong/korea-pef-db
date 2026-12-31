"""The key check may reach a preview address only, and never says the key. No network, no real uploader."""
import contextlib
import functools
import http.server
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

spec = importlib.util.spec_from_file_location("check_pages_upload", ROOT / "scripts/check_pages_upload.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

KEY, ACCOUNT = "made-up-key-for-this-test_0001", "made-up-account-0001"
MADE = "0a1b2c3d-0000-4000-8000-000000000001"
UPLOADER = """#!{python}
import json, os, sys
open({seen!r}, "w").write(json.dumps(dict(args=sys.argv[1:], env=sorted(os.environ), files=sorted(os.listdir(".")))))
print({words!r})
with open(os.environ["WRANGLER_OUTPUT_FILE_PATH"], "w") as told:
    told.write(json.dumps({row!r}) + "\\n")
sys.exit({code})
"""


class Host(http.server.BaseHTTPRequestHandler):
    project = {}
    kind, status, asked = "preview", 200, []

    def do_GET(self):
        Host.asked.append((self.path, self.headers.get("Authorization")))
        body = {"result": {"environment": Host.kind} if "/deployments/" in self.path else Host.project}
        if Host.status != 200:
            body = {"errors": [{"code": 10000, "message": "words that are not repeated"}]}
        self.send_response(Host.status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *_):
        pass


class CheckPagesUploadTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        site = self.folder / "out/site"
        (site / "brief").mkdir(parents=True)
        (site / "index.html").write_text("first page")
        (site / "brief/index.html").write_text("Brief")
        (site / check.publish.MANIFEST).write_bytes(check.publish.build_manifest(site))
        Host.project = {"production_branch": "main", "canonical_deployment": {"id": "live"}}
        Host.kind, Host.status, Host.asked = "preview", 200, []
        self.base = self.serve(Host)
        self.seen = self.folder / "seen.json"

    def serve(self, handler):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def run_upload(self, key=KEY, account=ACCOUNT, words="done", code=0, url="https://0a1b2c3d.theplaybook-kr.pages.dev"):
        program = self.folder / "uploader"
        program.write_text(UPLOADER.format(python=sys.executable, seen=str(self.seen), words=words, code=code,
                                           row={"type": "pages-deploy-detailed", "deployment_id": MADE, "url": url}))
        program.chmod(0o755)
        said = io.StringIO()
        env = {"CLOUDFLARE_API_TOKEN": key, "CLOUDFLARE_ACCOUNT_ID": account, "CLOUDFLARE_API_BASE_URL": self.base, "ANOTHER_SECRET": "x"}
        with mock.patch.dict(os.environ, env), mock.patch.object(check.time, "sleep"), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            ended = check.main(["upload", "--out", str(self.folder / "out"), "--wrangler", str(program)])
        for value in (key, account):
            if value:
                self.assertNotIn(value.strip(), said.getvalue())
        return ended, said.getvalue()

    def test_the_copy_goes_to_the_preview_branch(self):
        ended, said = self.run_upload()
        self.assertEqual(0, ended, said)
        seen = json.loads(self.seen.read_text())
        self.assertEqual(["pages", "deploy", str((self.folder / "out/site").resolve()), "--project-name", "theplaybook-kr", "--branch", "key-check"], seen["args"][:7])
        self.assertNotIn("ANOTHER_SECRET", seen["env"])
        self.assertEqual([], seen["files"])
        self.assertIn("the same deployment as before", said)
        self.assertEqual("https://0a1b2c3d.theplaybook-kr.pages.dev", json.loads((self.folder / "out/preview.json").read_text())["url"])

    def test_nothing_is_uploaded_when_the_branch_could_be_the_public_one(self):
        for branch in ("key-check", "", None):
            Host.project = {"production_branch": branch}
            ended, said = self.run_upload()
            self.assertEqual(1, ended)
            self.assertIn("nothing was uploaded", said)
            self.assertFalse(self.seen.exists())

    def test_an_upload_the_host_does_not_call_a_preview_is_an_error(self):
        Host.kind = "production"
        ended, said = self.run_upload()
        self.assertEqual(1, ended)
        self.assertIn("LOOK AT THE PUBLIC ADDRESS NOW", said)

    def test_an_upload_that_became_the_public_one_is_an_error(self):
        Host.project["canonical_deployment"] = {"id": MADE}
        self.assertEqual(1, self.run_upload()[0])

    def test_a_refused_key_stops_before_the_uploader(self):
        for status, words in ((400, "form"), (401, "refused"), (403, "refused"), (404, "no such project")):
            Host.status = status
            ended, said = self.run_upload()
            self.assertEqual(1, ended)
            self.assertIn(words, said)
            self.assertIn("10000", said)
            self.assertNotIn("not repeated", said)
            self.assertFalse(self.seen.exists())

    def test_a_missing_or_badly_pasted_key_is_not_said(self):
        for key, account in (("", ACCOUNT), (KEY, ""), (KEY + "\n", ACCOUNT), (" " + KEY, ACCOUNT), (KEY, ACCOUNT + " ")):
            ended, said = self.run_upload(key, account)
            self.assertEqual(1, ended)
            self.assertIn("nothing was uploaded", said)
            self.assertEqual([], Host.asked)

    def test_a_key_the_uploader_prints_is_taken_out(self):
        ended, said = self.run_upload(words=f"token {KEY} account {ACCOUNT}")
        self.assertEqual(1, ended)
        self.assertIn("token [CLOUDFLARE_API_TOKEN] account [CLOUDFLARE_ACCOUNT_ID]", said)
        self.assertIn("use a new key", said)

    def test_a_failed_uploader_and_a_changed_copy_stop(self):
        self.assertEqual(1, self.run_upload(code=1)[0])
        self.seen.unlink()
        (self.folder / "out/site/index.html").write_text("changed")
        self.assertIn("not the live site any more", self.run_upload()[1])
        self.assertFalse(self.seen.exists())

    def test_only_a_preview_address_is_compared(self):
        for url in ("https://theplaybook-kr.pages.dev", "https://key-check.theplaybook-kr.pages.dev.example", "http://0a1b2c3d.theplaybook-kr.pages.dev"):
            self.assertEqual(1, self.run_upload(url=url)[0])
            (self.folder / "out/preview.json").write_text(json.dumps({"url": url}))
            with self.assertRaises(check.Stop):
                check.compare(self.folder / "out")

    def test_every_file_is_compared(self):
        site = self.folder / "out/site"
        address = self.serve(functools.partial(check.publish.Pages, directory=str(site)))
        self.assertEqual(3, check.same_files(site, address, 0))
        other = self.folder / "other"
        other.mkdir()
        (other / "index.html").write_text("another page")
        with self.assertRaises(check.Stop):
            check.same_files(other, address, 0)

    def test_the_workflow_cannot_reach_the_public_address(self):
        flow = (ROOT / ".github/workflows/check-pages-upload-key.yml").read_text(encoding="utf-8")
        started = flow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual("workflow_dispatch:", started.strip())
        self.assertIn("permissions:\n  contents: read\n", flow)
        self.assertNotIn("--branch", flow)
        self.assertNotIn("pages deploy", flow)
        self.assertNotIn("CLOUDFLARE_API_BASE_URL", flow)
        self.assertNotIn("upload-artifact", flow)
        self.assertEqual(1, flow.count("secrets.CLOUDFLARE_API_TOKEN"))
        self.assertNotIn("inputs", flow)
        for action in re.findall(r"uses: (\S+)", flow):
            self.assertRegex(action, r"@[0-9a-f]{40}$")
        self.assertRegex(flow, r"npm ci [^\n]*--ignore-scripts")


if __name__ == "__main__":
    unittest.main()
