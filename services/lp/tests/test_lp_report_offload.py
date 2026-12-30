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

    def _purge_fixture(self, busy=False):
        fake = FakeGitHub(release_exists=True)
        store = off.ReleaseStore('pkkong/korea-pef-db', 'token-x', fake)
        blob, descriptor = off.seal('old', REPORT, KEY)
        asset_id = store.upload(7, descriptor['asset_name'], blob)
        stub = off.make_stub('old', descriptor, repository=store.repository, asset_id=asset_id)
        sha = '0' * 64
        objects = {f'runs/old/{sha}.manifest.json.gz': 10, f'runs/kept/{sha}.manifest.json.gz': 20,
                   'chunks/' + 'a' * 64 + '.txt.gz': 30, 'chunks/' + 'b' * 64 + '.txt.gz': 40, 'other/file': 5}
        archive = MagicMock()
        archive.referenced_objects.return_value = {f'runs/kept/{sha}.manifest.json.gz', 'chunks/' + 'b' * 64 + '.txt.gz'}
        archive.delete_objects.side_effect = lambda names: len(names)
        remaining = dict(objects)

        def listing(bucket):
            return dict(remaining)

        def delete(names):
            for name in names:
                remaining.pop(name)
            return len(names)
        archive.delete_objects.side_effect = delete
        patches = [patch.object(script, 'storage_maintenance_busy', return_value=busy),
                   patch.object(script, 'inspect', return_value=dict(snapshot([]), storage_bytes=1)),
                   patch.object(script, 'storage_objects', side_effect=listing),
                   patch.object(script, 'archive_stub_rows', return_value=[('kept', {'_lp_report_archive': {}})]),
                   patch('services.lp.src.lp_report_archive.validate_locator', return_value={}),
                   patch.object(script, 'offloaded_rows', return_value=[('old', stub)]),
                   patch.object(script, 'load_key', return_value=KEY)]
        return store, archive, remaining, patches

    def test_purge_deletes_only_verified_offloaded_runs_and_unreferenced_chunks(self):
        store, archive, remaining, patches = self._purge_fixture()
        for item in patches:
            item.start()
        try:
            result = script.purge_storage(store, archive, limit=10)
        finally:
            for item in patches:
                item.stop()
        self.assertEqual(result['verified_runs'], ['old'])
        self.assertEqual((result['deleted_run_objects'], result['deleted_chunks']), (1, 1))
        self.assertEqual(sorted(remaining), sorted(['runs/kept/' + '0' * 64 + '.manifest.json.gz',
                                                   'chunks/' + 'b' * 64 + '.txt.gz', 'other/file']))

    def test_purge_refuses_while_storage_maintenance_runs(self):
        store, archive, remaining, patches = self._purge_fixture(busy=True)
        for item in patches:
            item.start()
        try:
            with self.assertRaises(script.MaintenanceError):
                script.purge_storage(store, archive)
        finally:
            for item in patches:
                item.stop()
        archive.delete_objects.assert_not_called()

    def test_purge_keeps_storage_copy_when_release_asset_is_bad(self):
        store, archive, remaining, patches = self._purge_fixture()
        for item in patches:
            item.start()
        try:
            with patch.object(store, 'download', return_value=b'tampered'):
                with self.assertRaises(off.OffloadError):
                    script.purge_storage(store, archive)
        finally:
            for item in patches:
                item.stop()
        archive.delete_objects.assert_not_called()
        self.assertEqual(len(remaining), 5)

    def test_purge_keeps_chunks_while_unverified_runs_remain(self):
        store, archive, remaining, patches = self._purge_fixture()
        sha = '0' * 64
        remaining['runs/zz-later/' + sha + '.manifest.json.gz'] = 7
        for item in patches:
            item.start()
        rows = patch.object(script, 'offloaded_rows', return_value=[
            ('old', script.offloaded_rows.return_value[0][1]), ('zz-later', script.offloaded_rows.return_value[0][1])])
        try:
            with rows:
                result = script.purge_storage(store, archive, limit=1)
        finally:
            for item in patches:
                item.stop()
        self.assertEqual((result['remaining_runs'], result['deleted_chunks']), (1, 0))
        self.assertIn('chunks/' + 'a' * 64 + '.txt.gz', remaining)

    def test_workflow_is_manual_and_scoped(self):
        from pathlib import Path
        text = (Path(__file__).resolve().parents[3] / '.github/workflows/offload-lp-report-archive.yml').read_text()
        self.assertIn('workflow_dispatch:', text)
        self.assertNotIn('workflow_run', text)
        self.assertNotIn('schedule', text)
        self.assertIn('permissions:\n  contents: read', text)
        self.assertIn('persist-credentials: false', text)
        self.assertIn('group: lp-program-collection', text)
        self.assertIn('purge-storage', text)
        self.assertIn('actions: read', text)


class PublicationOffloadTests(unittest.TestCase):
    """Publication tier after Storage: sealed asset before any full JSONB write."""

    def setUp(self):
        import sys
        from pathlib import Path
        src = str(Path(__file__).resolve().parents[1] / 'src')
        if src not in sys.path:
            sys.path.insert(0, src)
        import publish_lp_programs
        self.pub = publish_lp_programs

    def _store(self, github):
        return off.ReleaseStore('pkkong/korea-pef-db', 'token', transport=github)

    def _json(self, report):
        return json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

    def test_verified_asset_returns_small_locator(self):
        github = FakeGitHub(release_exists=True)
        with patch.object(self.pub, 'publication_phase') as phases:
            stub = self.pub.offload_collection_report(REPORT, self._json(REPORT), 'run-9',
                                                      release_store=self._store(github), key_loader=lambda: KEY)
        meta = off.validate_stub(stub, 'run-9')
        self.assertEqual(meta['raw_bytes'], len(self._json(REPORT).encode()))
        self.assertNotIn('한글'.encode(), github.assets[meta['asset_id']][1])
        self.assertLess(len(json.dumps(stub)), 4096)
        self.assertIn('collection_report_offload', [c.args[0] for c in phases.call_args_list])

    def test_failures_return_none_so_database_path_keeps_report(self):
        def broken_key():
            raise ValueError('offload key unavailable')
        cases = {'key': (FakeGitHub(release_exists=True), broken_key),
                 'redirect': (FakeGitHub(release_exists=True, redirect_host='evil.example'), lambda: KEY)}
        for name, (github, loader) in cases.items():
            with self.subTest(case=name), patch.object(self.pub, 'publication_phase') as phases:
                stub = self.pub.offload_collection_report(REPORT, self._json(REPORT), 'run-9',
                                                          release_store=self._store(github), key_loader=loader)
                self.assertIsNone(stub)
                self.assertIn('collection_report_offload_fallback', [c.args[0] for c in phases.call_args_list])

    def test_missing_token_skips_release_entirely(self):
        with patch.dict('os.environ', {'GITHUB_REPOSITORY': 'pkkong/korea-pef-db'}, clear=True), \
             patch.object(self.pub, 'publication_phase') as phases, \
             patch.object(self.pub, '_offload_key') as key:
            self.assertIsNone(self.pub.offload_collection_report(REPORT, self._json(REPORT), 'run-9'))
        key.assert_not_called()
        self.assertEqual([c.args[0] for c in phases.call_args_list], ['collection_report_offload_unavailable'])

    def test_publish_prefers_offload_locator_over_full_report(self):
        stub = {off.MARKER: {'placeholder': True}}
        conn = MagicMock()
        conn.__enter__.return_value = conn
        with patch.object(self.pub, 'archive_collection_report', return_value=None), \
             patch.object(self.pub, 'offload_collection_report', return_value=stub) as offload, \
             patch.object(self.pub, 'connect', return_value=conn), \
             patch.object(self.pub, 'publication_revision', return_value='same'), \
             patch.object(self.pub, 'store_documents', return_value=0), \
             patch.object(self.pub, 'store_public_state'), \
             patch.object(self.pub, 'store_collection_report') as full, \
             patch.object(self.pub, 'store_report_locator') as locator, \
             patch.object(self.pub, 'publication_phase'):
            run_id = self.pub.publish_prepared({'notices': []}, {}, {}, 'same', 'multi_lp', wrap_json=lambda x: x)
        offload.assert_called_once()
        full.assert_not_called()
        locator.assert_called_once_with(conn, stub, run_id, 'multi_lp')

    def test_publication_tiers_release_then_storage_then_full_database_report(self):
        """Fixed data, real tier functions: release asset, release failing -> Storage, both failing."""
        import lp_report_archive
        real_release_store = off.ReleaseStore
        env = {'SUPABASE_URL': 'https://db.example', 'SUPABASE_SERVICE_ROLE_KEY': 'service',
               'SUPABASE_PUBLISHABLE_KEY': 'public', 'GITHUB_REPOSITORY': 'pkkong/korea-pef-db',
               'LP_REPORT_RELEASE_TOKEN': 'token'}

        def storage_stub(run_id, report):
            _, metadata, _ = lp_report_archive._prepare_chunks(report)
            return lp_report_archive.make_stub(run_id, metadata)

        def publish(storage_used, github):
            conn = MagicMock()
            conn.__enter__.return_value = conn
            conn.execute.return_value.fetchone.return_value = (storage_used,)
            archive = MagicMock()
            archive.put_verified.side_effect = storage_stub
            archive.assert_private = MagicMock()  # privacy probe passes
            with patch.dict('os.environ', env, clear=True), \
                 patch('lp_report_archive.ArchiveStore', return_value=archive), \
                 patch('lp_report_offload.ReleaseStore',
                       side_effect=lambda repo, token: real_release_store(repo, token, transport=github)), \
                 patch.object(self.pub, '_offload_key', return_value=KEY), \
                 patch.object(self.pub, 'connect', return_value=conn), \
                 patch.object(self.pub, 'publication_revision', return_value='same'), \
                 patch.object(self.pub, 'store_documents', return_value=0), \
                 patch.object(self.pub, 'store_public_state') as state, \
                 patch.object(self.pub, 'store_collection_report') as full, \
                 patch.object(self.pub, 'store_report_locator') as locator, \
                 patch.object(self.pub, 'publication_phase') as phases:
                run_id = self.pub.publish_prepared(REPORT, {}, {}, 'same', 'multi_lp', wrap_json=lambda x: x)
            state.assert_called_once()  # every tier still publishes the verified pages
            return run_id, archive, full, locator, [c.args[0] for c in phases.call_args_list]

        # 1. Release works: sealed release asset first; Storage is never touched,
        #    so no Supabase Storage egress (existing-chunk checks, readback).
        github = FakeGitHub(release_exists=True)
        run_id, archive, full, locator, phases = publish(0, github)
        archive.put_verified.assert_not_called()
        meta = off.validate_stub(locator.call_args.args[1], run_id)
        self.assertIn(meta['asset_id'], github.assets)
        full.assert_not_called()
        self.assertEqual([p for p in phases if p.startswith('collection_report_')],
                         ['collection_report_serialization', 'collection_report_offload'])

        # 2. Release fails, Storage has room: Storage locator, no full report.
        github = FakeGitHub(release_exists=True, redirect_host='evil.example')
        run_id, archive, full, locator, phases = publish(0, github)
        archive.put_verified.assert_called_once()
        self.assertTrue(lp_report_archive.is_archive_stub(locator.call_args.args[1]))
        full.assert_not_called()
        self.assertEqual([p for p in phases if p.startswith('collection_report_')],
                         ['collection_report_serialization', 'collection_report_offload_fallback',
                          'collection_report_archive'])

        # 3. Both fail: the complete report stays in the database; publication is not blocked.
        github = FakeGitHub(release_exists=True, redirect_host='evil.example')
        run_id, archive, full, locator, phases = publish(self.pub.REPORT_ARCHIVE_BUDGET, github)
        locator.assert_not_called()
        self.assertEqual(json.loads(full.call_args.args[1]), REPORT)
        self.assertIn('collection_report_archive_fallback', phases)
        self.assertIn('collection_report_offload_fallback', phases)

    def test_only_the_publication_job_gets_release_write(self):
        from pathlib import Path
        import re
        text = (Path(__file__).resolve().parents[3] / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        head, jobs = text.split('\njobs:\n', 1)
        self.assertIn('permissions:\n  contents: read', head)
        blocks = dict(re.findall(r'^  ([a-z0-9-]+):\n(.*?)(?=^  [a-z0-9-]+:\n|\Z)', jobs, re.S | re.M))
        self.assertIn('collect', blocks)
        # collect-fallback is the same save job on Ubuntu, run only when collect got no runner.
        savers = {'collect', 'collect-fallback'}
        for name, block in blocks.items():
            writes = 'contents: write' in block
            self.assertEqual(writes, name in savers, name)
            if name not in savers:
                self.assertNotIn('LP_REPORT_RELEASE_TOKEN', block, name)
        collect = blocks['collect']
        self.assertEqual(collect.count('contents: write'), 1)
        # Sealing needs AES-GCM; without it every offload silently falls back to the database.
        self.assertIn("'cryptography==44.0.0'", collect.split('- name: Apply LP schema', 1)[0])
        self.assertIn('persist-credentials: false', collect.split('- uses: actions/setup-python', 1)[0])
        steps = re.split(r'\n      - ', collect)
        with_token = [step for step in steps if 'LP_REPORT_RELEASE_TOKEN' in step]
        self.assertEqual(len(with_token), 1)
        self.assertTrue(with_token[0].startswith('name: Store evidence and publish verified pages'))
        self.assertIn('LP_REPORT_RELEASE_TOKEN: ${{ github.token }}', with_token[0])


if __name__ == '__main__':
    unittest.main()
