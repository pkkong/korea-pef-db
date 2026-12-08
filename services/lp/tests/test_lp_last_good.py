"""LP serves the last verified publication when Supabase reads fail."""
import gzip
import importlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from services.lp.src import export_lp_last_good

web = importlib.import_module('services.lp.web.app')
reader = importlib.import_module('services.lp.web.lp_program_data')
last_good = importlib.import_module('services.lp.web.lp_last_good')

ROOT = Path(__file__).resolve().parents[3]
PAGES_A = {
    'index.html': '<h1>목록 A</h1><a href="program-a.html">A</a><a href="/samples/lp/institution-x.html">X</a>'
                  '<a href="review.html">검토</a><a href="https://www.example.org/program-z.html">원문</a>',
    'program-a.html': '<h1>사업 A</h1><a href="index.html">목록</a>',
    'institution-x.html': '<h1>기관 X</h1>',
    'review.html': '<h1>검토 화면 PRIVATE-REVIEW</h1>',
}
ENV = {'SUPABASE_URL': 'https://db.example', 'SUPABASE_PUBLISHABLE_KEY': 'public-test-key'}


def http_402(*args, **kwargs):
    raise HTTPError('https://db.example/rest/v1/rpc/lp_program_page', 402, 'Payment Required', {}, io.BytesIO(b'{"message":"exceed_egress_quota"}'))


def live(pages, run_id, calls=None):
    def transport(req, timeout=None):
        name = json.loads(req.data)['page_name']
        if calls is not None:
            calls.append(name)
        if name not in pages:
            return io.BytesIO(b'null')
        return io.BytesIO(json.dumps({'page_html': pages[name], 'run_id': run_id}).encode())
    return transport


def reset_runtime():
    web._PAGE_CACHE.clear()
    web._LIVE_STATE.update(retry_at=0.0, error=None)
    last_good._CACHE.update(key=None, snapshot=None)


class LPLastGoodRuntimeTests(unittest.TestCase):
    def setUp(self):
        reset_runtime()
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / 'lp-public-last-good.json.gz'
        self.env = patch.dict(os.environ, {**ENV, 'LP_LAST_GOOD_PATH': str(self.path)})
        self.env.start()
        self.client = web.app.test_client()

    def tearDown(self):
        self.env.stop()
        self.directory.cleanup()
        reset_runtime()

    def package(self, pages=PAGES_A, run_id='run-A'):
        snapshot = last_good.build_snapshot(run_id, pages, published_at='2026-12-07T01:38:27+00:00', source='test')
        last_good.write_snapshot(snapshot, self.path, allow_fewer_pages=True)
        return snapshot

    def test_live_read_is_served_and_reported_ok(self):
        self.package()
        with patch.object(reader, 'urlopen', side_effect=live(PAGES_A, 'run-B')):
            response = self.client.get('/')
            health = self.client.get('/health.json').get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['X-LP-Data-Source'], 'supabase')
        self.assertEqual(response.headers['X-LP-Run'], 'run-B')
        self.assertEqual((health['status'], health['served_from'], health['run_id'], health['stale']), ('ok', 'live', 'run-B', False))
        self.assertEqual(health['last_good']['run_id'], 'run-A')

    def test_402_serves_last_good_list_and_detail_and_health_names_it(self):
        snapshot = self.package()
        with patch.object(reader, 'urlopen', side_effect=http_402) as transport:
            index = self.client.get('/')
            detail = self.client.get('/program-a.html')
            legacy = self.client.get('/samples/lp/institution-x.html')
            health = self.client.get('/health.json')
        for response in (index, detail, legacy):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['X-LP-Data-Source'], 'last-good')
            self.assertEqual(response.headers['X-LP-Run'], 'run-A')
            self.assertEqual(response.headers['X-LP-Cache'], 'last_good')
        self.assertIn('사업 A', detail.text)
        self.assertEqual(health.status_code, 200)
        body = health.get_json()
        self.assertEqual((body['status'], body['data_source'], body['served_from'], body['stale']), ('degraded', 'last_good', 'last_good', True))
        self.assertEqual(body['live_error'], 'http_402')
        self.assertEqual(body['publication']['run_id'], 'run-A')
        self.assertEqual(body['publication']['content_sha256'], snapshot['content_sha256'])
        self.assertEqual(body['publication']['published_at'], '2026-12-07T01:38:27+00:00')
        # One failed read pauses live reads; later requests do not retry each time.
        self.assertEqual(transport.call_count, 1)

    def test_unknown_detail_is_404_and_review_is_never_served_from_copy(self):
        self.package()
        with patch.object(reader, 'urlopen', side_effect=http_402):
            self.assertEqual(self.client.get('/program-unknown.html').status_code, 404)
            review = self.client.get('/review.html')
            self.assertEqual(review.status_code, 503)
            self.assertEqual(review.headers['Cache-Control'], 'no-store')
            self.assertNotIn('PRIVATE-REVIEW', review.text)
        with gzip.open(self.path, 'rb') as handle:
            stored = json.loads(handle.read())
        self.assertNotIn('review.html', stored['pages'])
        self.assertNotIn('PRIVATE-REVIEW', json.dumps(stored, ensure_ascii=False))

    def test_402_without_last_good_stays_503(self):
        with patch.object(reader, 'urlopen', side_effect=http_402):
            self.assertEqual(self.client.get('/').status_code, 503)
            self.assertEqual(self.client.get('/program-a.html').status_code, 503)
            health = self.client.get('/health.json')
        self.assertEqual(health.status_code, 503)
        self.assertEqual(health.get_json()['status'], 'unavailable')
        self.assertIsNone(health.get_json()['last_good'])

    def test_tampered_copy_is_ignored(self):
        self.package()
        with gzip.open(self.path, 'rb') as handle:
            stored = json.loads(handle.read())
        stored['pages']['program-a.html']['html'] = '<h1>changed</h1>'
        with gzip.open(self.path, 'wb') as handle:
            handle.write(json.dumps(stored).encode())
        with patch.object(reader, 'urlopen', side_effect=http_402):
            self.assertEqual(self.client.get('/').status_code, 503)

    def test_invalid_live_response_does_not_replace_last_good(self):
        self.package()
        def invalid(req, timeout=None):
            return io.BytesIO(json.dumps({'page_html': '', 'run_id': 'run-partial'}).encode())
        with patch.object(reader, 'urlopen', side_effect=invalid):
            response = self.client.get('/')
            self.assertEqual(response.headers['X-LP-Run'], 'run-A')
            self.assertEqual(self.client.get('/health.json').get_json()['live_error'], 'invalid_response')
        self.assertEqual(last_good.read_snapshot(self.path)['run_id'], 'run-A')

    def test_recovery_switches_to_newest_publication(self):
        self.package()
        clock = [1000.0]
        with patch.object(web.time, 'monotonic', lambda: clock[0]):
            with patch.object(reader, 'urlopen', side_effect=http_402):
                self.assertEqual(self.client.get('/').headers['X-LP-Run'], 'run-A')
            clock[0] += 31  # the live-read pause after a failure has passed
            with patch.object(reader, 'urlopen', side_effect=live(PAGES_A, 'run-C')):
                response = self.client.get('/program-a.html')
                health = self.client.get('/health.json').get_json()
        self.assertEqual((response.headers['X-LP-Data-Source'], response.headers['X-LP-Run']), ('supabase', 'run-C'))
        self.assertEqual((health['status'], health['run_id'], health['live_error']), ('ok', 'run-C', None))

    def test_refresh_forces_a_live_check_during_pause(self):
        self.package()
        with patch.object(reader, 'urlopen', side_effect=http_402):
            self.client.get('/')
        with patch.object(reader, 'urlopen', side_effect=live(PAGES_A, 'run-D')):
            self.assertEqual(self.client.get('/').headers['X-LP-Run'], 'run-A')
            self.assertEqual(self.client.get('/health.json?refresh=1').get_json()['run_id'], 'run-D')

    def test_new_instance_serves_packaged_copy(self):
        self.package()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            for name in ('app.py', 'lp_program_data.py', 'lp_last_good.py'):
                shutil.copy(ROOT / 'services/lp/web' / name, target / name)
            shutil.copy(ROOT / 'services/shared/web/service_assets.py', target / 'service_assets.py')
            (target / 'last_good').mkdir()
            shutil.copy(self.path, target / 'last_good' / 'lp-public-last-good.json.gz')
            code = '''import io, json, urllib.request
from urllib.error import HTTPError
def refuse(*args, **kwargs):
    raise HTTPError("https://db.example", 402, "Payment Required", {}, io.BytesIO(b""))
import lp_program_data
lp_program_data.urlopen = refuse
import app
client = app.app.test_client()
index = client.get("/")
assert index.status_code == 200 and index.headers["X-LP-Run"] == "run-A", index.status_code
assert client.get("/program-a.html").status_code == 200
assert client.get("/program-unknown.html").status_code == 404
health = client.get("/health.json").get_json()
assert health["served_from"] == "last_good" and health["publication"]["run_id"] == "run-A", health
print("ok")
'''
            environment = {k: v for k, v in os.environ.items() if k not in {'PYTHONPATH', 'LP_LAST_GOOD_PATH'}}
            dependency_root = Path(importlib.util.find_spec('flask').origin).resolve().parent.parent
            environment['PYTHONPATH'] = os.pathsep.join([str(target), str(dependency_root)])
            result = subprocess.run([sys.executable, '-c', code], cwd=target, env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class LPLastGoodBuilderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / 'copy.json.gz'

    def tearDown(self):
        self.directory.cleanup()

    @staticmethod
    def fetcher(pages, run_ids=None, fail_on=None):
        served = []
        def fetch(name):
            served.append(name)
            if name == fail_on:
                raise TimeoutError
            if name not in pages:
                return None
            run_id = run_ids.pop(0) if run_ids else 'run-A'
            return {'page_html': pages[name], 'run_id': run_id}
        fetch.served = served
        return fetch

    def test_crawl_collects_public_pages_only(self):
        fetch = self.fetcher({**PAGES_A, 'index.html': PAGES_A['index.html'] + '<a href="program-gone.html">x</a>'})
        run_id, pages, missing = last_good.crawl_public_pages(fetch)
        self.assertEqual(run_id, 'run-A')
        self.assertEqual(sorted(pages), ['index.html', 'institution-x.html', 'program-a.html'])
        self.assertEqual(missing, ['program-gone.html'])
        self.assertNotIn('review.html', fetch.served)

    def test_failed_or_changing_crawl_never_replaces_existing_copy(self):
        last_good.write_snapshot(last_good.build_snapshot('run-A', PAGES_A, source='test'), self.path)
        before = self.path.read_bytes()
        with self.assertRaises(TimeoutError):
            last_good.crawl_public_pages(self.fetcher(PAGES_A, fail_on='program-a.html'))
        with self.assertRaises(last_good.LastGoodError):
            last_good.crawl_public_pages(self.fetcher(PAGES_A, run_ids=['run-A', 'run-B', 'run-B', 'run-B']))
        smaller = last_good.build_snapshot('run-B', {'index.html': '<h1>B</h1>'}, source='test')
        with self.assertRaises(last_good.LastGoodError):
            last_good.write_snapshot(smaller, self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_cli_failure_keeps_existing_copy(self):
        last_good.write_snapshot(last_good.build_snapshot('run-A', PAGES_A, source='test'), self.path)
        before = self.path.read_bytes()
        with patch.dict(os.environ, ENV), patch.object(reader, 'urlopen', side_effect=http_402), \
                patch('sys.stderr', new_callable=io.StringIO) as stderr:
            self.assertEqual(last_good.main(['build', '--output', str(self.path)]), 1)
        self.assertIn('HTTPError', stderr.getvalue())
        self.assertNotIn('public-test-key', stderr.getvalue())
        self.assertEqual(self.path.read_bytes(), before)

    def test_state_export_excludes_review_and_keeps_published_time(self):
        state = Path(self.directory.name) / 'state.json'
        state.write_text(json.dumps({'run_id': 'run-S', 'updated_at': '2026-12-07T01:38:27Z', 'pages': PAGES_A}))
        with patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(last_good.main(['build', '--output', str(self.path), '--state-json', str(state)]), 0)
        stored = last_good.read_snapshot(self.path)
        self.assertEqual((stored['run_id'], stored['published_at'], stored['page_count']), ('run-S', '2026-12-07T01:38:27Z', 3))
        self.assertNotIn('review.html', stored['pages'])


class LPRecoveryExportTests(unittest.TestCase):
    def test_sql_export_reads_only_public_pages_from_the_committed_publication(self):
        connection = MagicMock()
        published = datetime(2026, 12, 7, tzinfo=timezone.utc)
        public = [(name, html) for name, html in PAGES_A.items()
                  if re.fullmatch(export_lp_last_good.PUBLIC_NAME_SQL, name)]
        metadata = MagicMock()
        metadata.fetchone.return_value = ('published-run', published)
        volume = MagicMock()
        volume.fetchone.return_value = (len(public), 1024)
        connection.execute.side_effect = [None, None, None, metadata, volume, public]

        snapshot = export_lp_last_good.read_public_snapshot(connection)

        self.assertEqual(snapshot['run_id'], 'published-run')
        self.assertEqual(snapshot['published_at'], published.isoformat())
        self.assertEqual(set(snapshot['pages']), {'index.html', 'institution-x.html', 'program-a.html'})
        self.assertEqual(connection.execute.call_args_list[0].args, (
            'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY',
        ))
        for call in connection.execute.call_args_list[-2:]:
            self.assertIn('jsonb_each_text(state.pages)', call.args[0])
            self.assertIn('state.id = 1', call.args[0])
            self.assertEqual(call.args[1], (export_lp_last_good.PUBLIC_NAME_SQL,))

    def test_sql_export_refuses_to_download_over_its_size_bound(self):
        connection = MagicMock()
        metadata = MagicMock()
        metadata.fetchone.return_value = ('published-run', datetime(2026, 12, 7, tzinfo=timezone.utc))
        volume = MagicMock()
        volume.fetchone.return_value = (2, export_lp_last_good.MAX_PUBLIC_BYTES + 1)
        connection.execute.side_effect = [None, None, None, metadata, volume]

        with self.assertRaisesRegex(last_good.LastGoodError, 'exceeds'):
            export_lp_last_good.read_public_snapshot(connection)
        self.assertEqual(connection.execute.call_count, 5)


if __name__ == '__main__':
    unittest.main()
