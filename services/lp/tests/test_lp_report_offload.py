"""Sealed release-asset archive contracts (S-2), without network or database."""
import json
import unittest
from unittest.mock import MagicMock, patch

from services.lp.src import lp_report_offload as off
from scripts import offload_lp_collection_reports as script

REPORT = {'notices': [{'url': 'https://official.example/1', 'body': '한글 본문' * 3000}], 'zero': 0, 'none': None}
KEY = bytes(range(32))


class FakeGitHub:
    """Minimal release API: one release, assets stored in memory, downloads redirect."""

    def __init__(self, release_exists=False, redirect_host='objects.githubusercontent.com'):
        self.release = {'id': 7, 'tag_name': off.RELEASE_TAG} if release_exists else None
        self.assets, self.calls, self.redirect_host = {}, [], redirect_host

    def __call__(self, method, url, headers, body, max_bytes, timeout):
        self.calls.append((method, url, dict(headers)))
        if url.endswith(f'/releases/tags/{off.RELEASE_TAG}'):
            return (200, {}, json.dumps(self.release).encode()) if self.release else (404, {}, b'{}')
        if method == 'POST' and url.endswith('/releases'):
            payload = json.loads(body)
            assert payload['prerelease'] is True and payload['tag_name'] == off.RELEASE_TAG
            self.release = {'id': 7, 'tag_name': off.RELEASE_TAG}
            return 201, {}, json.dumps(self.release).encode()
        if '/releases/7/assets?per_page' in url:
            listing = [{'id': i, 'name': n, 'size': len(b)} for i, (n, b) in self.assets.items()]
            return 200, {}, json.dumps(listing).encode()
        if method == 'POST' and url.startswith(off.UPLOADS):
            name = url.split('name=')[1]
            asset_id = 100 + len(self.assets)
            self.assets[asset_id] = (name, body)
            return 201, {}, json.dumps({'id': asset_id, 'name': name, 'size': len(body)}).encode()
        if '/releases/assets/' in url:
            asset_id = int(url.rsplit('/', 1)[1])
            return 302, {'Location': f'https://{self.redirect_host}/blob/{asset_id}'}, b''
        if '/blob/' in url:
            assert 'Authorization' not in headers
            data = self.assets[int(url.rsplit('/', 1)[1])][1]
            if len(data) > max_bytes:
                raise off.OffloadError('release response exceeds limit')
            return 200, {}, data
        raise AssertionError(url)


class SealTests(unittest.TestCase):
    def test_round_trip_restores_identical_report(self):
        blob, meta = off.seal('run-1', REPORT, KEY)
        self.assertTrue(blob.startswith(off.MAGIC))
        self.assertNotIn('한글'.encode(), blob)
        self.assertEqual(off.open_blob('run-1', blob, meta, KEY), REPORT)

    def test_tamper_wrong_key_and_wrong_run_are_rejected(self):
        blob, meta = off.seal('run-1', REPORT, KEY)
        bad = blob[:-1] + bytes([blob[-1] ^ 1])
        with self.assertRaises(off.OffloadError):
            off.open_blob('run-1', bad, meta, KEY)
        with self.assertRaises(off.OffloadError):
            off.open_blob('run-1', blob, meta, bytes(32))
        with self.assertRaises(off.OffloadError):
            off.open_blob('run-2', blob, meta, KEY)  # run id is bound as associated data

    def test_stub_schema_is_strict(self):
        _, meta = off.seal('run-1', REPORT, KEY)
        stub = off.make_stub('run-1', meta, repository='pkkong/korea-pef-db', asset_id=5)
        self.assertTrue(off.is_offload_stub(stub))
        self.assertLess(len(json.dumps(stub)), script.MIN_REPORT_BYTES)
        with self.assertRaises(off.OffloadError):
            off.validate_stub(stub, 'other-run')
        broken = json.loads(json.dumps(stub))
        broken[off.MARKER]['extra'] = 1
        with self.assertRaises(off.OffloadError):
            off.validate_stub(broken)


class ReleaseStoreTests(unittest.TestCase):
    def test_creates_prerelease_uploads_and_downloads_without_leaking_token(self):
        fake = FakeGitHub()
        store = off.ReleaseStore('pkkong/korea-pef-db', 'token-x', fake)
        release = store.ensure_release()
        asset = store.upload(release['id'], 'run-1-abc.bin', b'sealed')
        self.assertEqual(store.download(asset, 6), b'sealed')
        # Same bytes reuse the asset; different bytes under the same name are refused.
        self.assertEqual(store.upload(release['id'], 'run-1-abc.bin', b'sealed'), asset)
        with self.assertRaises(off.OffloadError):
            store.upload(release['id'], 'run-1-abc.bin', b'other!')

    def test_redirect_to_unexpected_host_is_refused(self):
        fake = FakeGitHub(release_exists=True, redirect_host='evil.example')
        store = off.ReleaseStore('pkkong/korea-pef-db', 'token-x', fake)
        fake.assets[100] = ('a.bin', b'x')
        with self.assertRaises(off.OffloadError):
            store.download(100, 1)


def snapshot(candidates):
    return {'candidate_runs': candidates, 'published': {'run_id': 'current'}, 'reviews': {'md5': 'same'}}


class OffloadScriptTests(unittest.TestCase):
    def test_database_reports_are_sealed_read_back_then_replaced(self):
        fake = FakeGitHub()
        store = off.ReleaseStore('pkkong/korea-pef-db', 'token-x', fake)
        replaced = {}

        def replace(run_id, revision, stub, keep=3, **kwargs):
            replaced[run_id] = stub
            return 'offloaded'
        with patch.object(script, 'inspect', side_effect=[snapshot(['old']), snapshot([])]), \
                patch.object(script, 'ensure_key', return_value=KEY), \
                patch.object(script, 'read_report', return_value=(REPORT, '42')), \
                patch.object(script, 'replace_row', side_effect=replace):
            result = script.offload(store, limit=5)
        self.assertEqual([r['status'] for r in result['results']], ['offloaded'])
        meta = off.validate_stub(replaced['old'], 'old')
        name, blob = fake.assets[meta['asset_id']]
        self.assertEqual(name, meta['asset_name'])
        self.assertEqual(off.open_blob('old', blob, meta, KEY), REPORT)

    def test_public_state_change_fails_the_batch(self):
        store = off.ReleaseStore('pkkong/korea-pef-db', 'token-x', FakeGitHub())
        changed = dict(snapshot([]), published={'run_id': 'new'})
        with patch.object(script, 'inspect', side_effect=[snapshot([]), changed]), \
                patch.object(script, 'ensure_key', return_value=KEY):
            with self.assertRaises(script.MaintenanceError):
                script.offload(store)

    def test_protected_rows_are_not_replaced(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        with patch.object(script, 'connect', return_value=conn), \
                patch.object(script, 'protected_runs', return_value={'current'}):
            self.assertEqual(script.replace_row('current', '1', {'x': 1}), 'protected')
        self.assertFalse(any('UPDATE' in str(call) for call in conn.execute.call_args_list))

    def test_workflow_is_manual_and_scoped(self):
        from pathlib import Path
        text = (Path(__file__).resolve().parents[3] / '.github/workflows/offload-lp-report-archive.yml').read_text()
        self.assertIn('workflow_dispatch:', text)
        self.assertNotIn('workflow_run', text)
        self.assertNotIn('schedule', text)
        self.assertIn('permissions:\n  contents: read', text)
        self.assertIn('persist-credentials: false', text)
        self.assertIn('group: lp-program-collection', text)


if __name__ == '__main__':
    unittest.main()
