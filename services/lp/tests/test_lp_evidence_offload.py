"""Raw evidence offload (S-2 B) contracts, without network or database."""
import base64
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from services.lp.src import lp_evidence_offload as ev  # noqa: E402
from services.lp.src import lp_report_offload as off  # noqa: E402
from services.lp.src import prepare_lp_history_publication as history  # noqa: E402
from scripts import offload_lp_evidence as script  # noqa: E402

KEY = bytes(range(32))
REPO = 'pkkong/korea-pef-db'
RAW = base64.b64encode(bytes(range(256)) * 400).decode()


def document(n, *, owner_closed=False):
    return {
        'url': f'https://official.example/notice/{n}', 'title': f'공고 {n}', 'date': '2026-11-02',
        'body': '출자사업 본문 ' * 40, 'sha256': f'{n:064x}', 'attachments': [f'https://official.example/file/{n}'],
        'attachment_texts': {f'https://official.example/file/{n}': '첨부 판독 텍스트 ' * 30},
        'attachment_hashes': {f'https://official.example/file/{n}': f'{n + 1:064x}'},
        'detail_proof': {'kind': 'detail', 'sha256': f'{n + 2:064x}', 'byte_length': 9000, 'raw_base64': RAW},
        'attachment_proofs': {f'https://official.example/file/{n}': {
            'kind': 'attachment', 'sha256': f'{n + 3:064x}', 'checked_at': '2026-11-02T01:00:00+00:00',
            'extracted': '추출 텍스트 ' * 50, 'raw_base64': RAW}},
        'attachment_bytes': {f'https://official.example/file/{n}': RAW},
        'discovery_provenance': {'kind': 'listing', 'owner_closed': owner_closed, 'detail_sha256': f'{n + 4:064x}',
                                 'detail_html': '<html>' + 'x' * 5000 + '</html>',
                                 'listing': {'url': 'https://official.example/list', 'sha256': f'{n + 5:064x}',
                                             'html': '<table>' + 'y' * 5000 + '</table>'}},
        'checked_at': '2026-11-02T01:00:00+00:00', 'zero': 0, 'none': None,
    }


class Strip(unittest.TestCase):
    def test_skeleton_keeps_text_hashes_urls_and_times(self):
        original = document(1, owner_closed=True)
        skeleton = ev.strip_document(original)
        for key in ('body', 'attachment_texts', 'attachment_hashes', 'sha256', 'url', 'checked_at', 'zero', 'none'):
            self.assertEqual(skeleton[key], original[key])
        proof = skeleton['attachment_proofs']['https://official.example/file/1']
        self.assertEqual(proof['extracted'], original['attachment_proofs']['https://official.example/file/1']['extracted'])
        self.assertNotIn('raw_base64', proof)
        self.assertNotIn('raw_base64', skeleton['detail_proof'])
        self.assertEqual(skeleton['detail_proof']['sha256'], original['detail_proof']['sha256'])
        self.assertEqual(skeleton['attachment_bytes'], {})
        provenance = skeleton['discovery_provenance']
        self.assertIs(provenance['owner_closed'], True)
        self.assertNotIn('detail_html', provenance)
        self.assertEqual(provenance['listing'], {'url': 'https://official.example/list', 'sha256': f'{6:064x}'})
        self.assertGreater(ev.saving_bytes(original), ev.MIN_SAVING_BYTES)
        self.assertEqual(original['detail_proof']['raw_base64'], RAW)  # input untouched

    def test_large_text_outside_heavy_keys_is_kept(self):
        original = document(2)
        original['discovery_provenance']['note'] = 'z' * 1000
        original['attachment_proofs']['https://official.example/file/2']['extracted'] = '긴 본문 ' * 20000
        skeleton = ev.strip_document(original)
        self.assertEqual(skeleton['discovery_provenance']['note'], 'z' * 1000)
        self.assertEqual(skeleton['attachment_proofs']['https://official.example/file/2']['extracted'],
                         original['attachment_proofs']['https://official.example/file/2']['extracted'])

    def test_skeleton_cannot_be_stripped_again(self):
        with self.assertRaises(ev.EvidenceError):
            ev.strip_document({ev.MARKER: {}})


def sealed(entries, salt='0a0b0c0d'):
    bundle = ev.bundle_id(entries, salt)
    blob, descriptor = ev.seal_bundle(bundle, entries, KEY)
    return bundle, blob, descriptor


def entry(n):
    return {'source_url': f'https://official.example/notice/{n}', 'content_hash': f'h{n}', 'document': document(n)}


class Hydrate(unittest.TestCase):
    def setUp(self):
        ev._bundles.clear()
        self.entries = [entry(1), entry(2)]
        self.bundle, self.blob, self.descriptor = sealed(self.entries)
        self.skeletons = [ev.make_skeleton(e['document'], source_url=e['source_url'], content_hash=e['content_hash'],
                                           descriptor=self.descriptor, repository=REPO, bundle=self.bundle)
                          for e in self.entries]
        self.downloads = []

    def download(self, meta):
        self.downloads.append(meta['asset_name'])
        return self.blob

    def test_documents_without_locator_cost_nothing(self):
        plain = [document(3)]
        result = ev.hydrate_documents(None, plain, download=self.fail, key_loader=self.fail)
        self.assertEqual(result, plain)

    def test_skeletons_return_exact_originals_with_one_download(self):
        result = ev.hydrate_documents(None, self.skeletons + [document(9)], download=self.download,
                                      key_loader=lambda key_id: KEY)
        self.assertEqual(result, [e['document'] for e in self.entries] + [document(9)])
        self.assertEqual(len(self.downloads), 1)

    def test_tampered_skeleton_or_blob_fails_closed(self):
        changed = copy.deepcopy(self.skeletons[0])
        changed['body'] = '다른 본문'
        with self.assertRaisesRegex(ev.EvidenceError, 'skeleton differs'):
            ev.hydrate_documents(None, [changed], download=self.download, key_loader=lambda key_id: KEY)
        ev._bundles.clear()
        broken = self.blob[:-1] + bytes([self.blob[-1] ^ 1])
        with self.assertRaisesRegex(ev.EvidenceError, 'checksum'):
            ev.hydrate_documents(None, self.skeletons[:1], download=lambda meta: broken, key_loader=lambda key_id: KEY)
        ev._bundles.clear()
        with self.assertRaisesRegex(ev.EvidenceError, 'key'):
            ev.hydrate_documents(None, self.skeletons[:1], download=self.download, key_loader=lambda key_id: bytes(32))

    def test_missing_download_is_an_error_not_an_empty_cache(self):
        def unavailable(meta):
            raise ev.EvidenceError('evidence download failed (HTTP 404)')
        with self.assertRaisesRegex(ev.EvidenceError, '404'):
            ev.hydrate_documents(None, self.skeletons, download=unavailable, key_loader=lambda key_id: KEY)

    def test_public_download_follows_only_object_hosts(self):
        calls = []

        def transport(method, url, headers, body, limit, timeout):
            calls.append((url, dict(headers)))
            if url.startswith('https://github.com/'):
                return 302, {'Location': 'https://release-assets.githubusercontent.com/x'}, b''
            return 200, {}, b'sealed'
        self.assertEqual(ev.public_download(REPO, 'a.bin', 6, transport), b'sealed')
        self.assertTrue(calls[0][0].endswith('/releases/download/lp-evidence-archive/a.bin'))
        self.assertNotIn('Authorization', calls[0][1])

        def evil(method, url, headers, body, limit, timeout):
            return 302, {'Location': 'https://attacker.example/x'}, b''
        with self.assertRaisesRegex(ev.EvidenceError, 'unexpected host'):
            ev.public_download(REPO, 'a.bin', 6, evil)

    def test_reader_compares_the_hydrated_original(self):
        reader_module = sys.modules[history.hydrate_documents.__module__]
        reader_module._bundles.clear()
        original = self.entries[0]['document']
        from services.lp.src.publish_lp_programs import document_hash
        digest = document_hash(original)
        meta = self.skeletons[0][ev.MARKER]
        skeleton = ev.make_skeleton(original, source_url=original['url'], content_hash=digest,
                                    descriptor=self.descriptor, repository=REPO, bundle=self.bundle)
        reader_module._bundles[(REPO, meta['asset_name'], meta['blob_sha256'])] = {(original['url'], digest): original}

        class Conn:
            def execute(self, sql, params=None):
                class Rows:
                    def fetchall(self_inner):
                        return [(original['url'], digest, skeleton)]
                return Rows()
        self.assertEqual(history.retained_documents(Conn(), [original]),
                         [{'url': original['url'], 'content_hash': digest}])
        reader_module._bundles.clear()

        class Offline(Conn):
            def execute(self, sql, params=None):
                if 'report_offload_keys' in sql:
                    raise RuntimeError('no key in this test')
                return super().execute(sql, params)
        with self.assertRaises(Exception):
            history.retained_documents(Offline(), [original])

    def fail(self, *args):
        raise AssertionError('must not be called')


class FakeRelease:
    """In-memory release: upload, list, redirect download; failures can be injected."""

    def __init__(self):
        self.assets, self.release, self.fail_uploads, self.next_id = {}, None, set(), 100

    def __call__(self, method, url, headers, body, limit, timeout):
        if url.endswith(f'/releases/tags/{ev.RELEASE_TAG}'):
            return (200, {}, json.dumps(self.release).encode()) if self.release else (404, {}, b'{}')
        if method == 'POST' and url.endswith('/releases'):
            self.release = {'id': 9, 'tag_name': json.loads(body)['tag_name']}
            return 201, {}, json.dumps(self.release).encode()
        if '/releases/9/assets?per_page' in url:
            page = int(url.rsplit('page=', 1)[1])
            listing = [{'id': i, 'name': n, 'size': len(b)} for i, (n, b) in sorted(self.assets.items())]
            return 200, {}, json.dumps(listing[(page - 1) * 100:page * 100]).encode()
        if method == 'POST' and url.startswith(off.UPLOADS):
            name = url.split('name=')[1]
            if any(name.endswith(suffix) for suffix in self.fail_uploads):
                return 500, {}, b'{}'
            self.next_id += 1
            self.assets[self.next_id] = (name, body)
            return 201, {}, json.dumps({'id': self.next_id, 'name': name, 'size': len(body)}).encode()
        if '/releases/assets/' in url:
            return 302, {'Location': f"https://objects.githubusercontent.com/blob/{url.rsplit('/', 1)[1]}"}, b''
        if '/blob/' in url:
            name, blob = self.assets[int(url.rsplit('/', 1)[1])]
            return 200, {}, blob
        raise AssertionError(url)

    def corrupt(self, suffix):
        for asset_id, (name, blob) in self.assets.items():
            if name.endswith(suffix):
                self.assets[asset_id] = (name, blob[:-1] + bytes([blob[-1] ^ 1]))


class FakeTable:
    def __init__(self, documents):
        self.rows = {(d['url'], f'h{i}'): [1, copy.deepcopy(d)] for i, d in enumerate(documents)}
        self.public = {'published': {'run_id': 'r1'}, 'reviews': {'count': 0}}

    def candidate_keys(self):
        return sorted(k for k, (_, d) in self.rows.items() if not ev.is_offloaded(d))

    def offloaded_keys(self):
        return sorted(k for k, (_, d) in self.rows.items() if ev.is_offloaded(d))

    def fetch_rows(self, keys):
        return {k: (str(self.rows[k][0]), copy.deepcopy(self.rows[k][1])) for k in keys if k in self.rows}

    def replace(self, identity, revision, new, *, offloaded):
        row = self.rows.get(identity)
        if not row or str(row[0]) != revision or ev.is_offloaded(row[1]) != offloaded:
            return None
        row[0] += 1
        row[1] = json.loads(json.dumps(new))
        return copy.deepcopy(row[1])


class Stages(unittest.TestCase):
    def setUp(self):
        ev._bundles.clear()
        self.originals = [document(n) for n in range(6)]
        self.table = FakeTable(self.originals)
        self.github = FakeRelease()
        self.store = off.ReleaseStore(REPO, 'token', transport=self.github, release_tag=ev.RELEASE_TAG,
                                      release_name=script.RELEASE_NAME, release_body=script.RELEASE_BODY)
        patches = [patch.object(script, 'candidate_keys', self.table.candidate_keys),
                   patch.object(script, 'offloaded_keys', self.table.offloaded_keys),
                   patch.object(script, 'fetch_rows', self.table.fetch_rows),
                   patch.object(script, 'replace_document', self.table.replace),
                   patch.object(script, 'load_key', lambda key_id=None: KEY),
                   patch.object(script, 'public_state', lambda: copy.deepcopy(self.table.public)),
                   patch.object(ev, 'BUNDLE_RAW_LIMIT', 120_000)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.before = copy.deepcopy(self.table.rows)

    def bins(self):
        return sorted(n for n, _ in self.github.assets.values() if n.endswith('.bin'))

    def test_offload_uploads_verified_bundles_and_never_writes_the_database(self):
        result = script.offload(self.store, limit=40)
        self.assertEqual(sum(b['documents'] for b in result['uploaded']), 6)
        self.assertGreater(len(result['uploaded']), 1)
        self.assertEqual(self.table.rows, self.before)
        self.assertEqual(len(self.github.assets), 2 * len(result['uploaded']))
        again = script.offload(self.store, limit=40)
        self.assertEqual((again['uploaded'], again['already_archived']), ([], 6))

    def test_upload_failure_leaves_database_and_purge_untouched(self):
        self.github.fail_uploads.add('.bin')
        with self.assertRaisesRegex(off.OffloadError, 'upload failed'):
            script.offload(self.store, limit=40)
        self.assertEqual(self.table.rows, self.before)
        result = script.purge(self.store, limit=100, confirm=True)
        self.assertEqual((result['purged'], result['not_archived']), ([], 6))

    def test_half_uploaded_bundle_is_ignored_and_offloaded_again(self):
        self.github.fail_uploads.add('.json')
        with self.assertRaisesRegex(off.OffloadError, 'upload failed'):
            script.offload(self.store, limit=40)
        self.github.fail_uploads.clear()
        index, invalid, _ = script.archive_index(self.store, 9, KEY)
        self.assertEqual((index, [i['reason'] for i in invalid]), ({}, ['bundle descriptor missing']))
        result = script.offload(self.store, limit=40)
        self.assertEqual(sum(b['documents'] for b in result['uploaded']), 6)
        self.assertEqual(len(result['invalid_assets']), 1)

    def test_hash_mismatch_bundle_is_never_used_for_purge(self):
        script.offload(self.store, limit=40)
        first = self.bins()[0]
        self.github.corrupt(first)
        result = script.purge(self.store, limit=100, confirm=True)
        self.assertEqual([i['asset'] for i in result['invalid_assets']], [first])
        self.assertGreater(result['not_archived'], 0)
        self.assertEqual(len(result['purged']) + result['not_archived'], 6)
        retry = script.offload(self.store, limit=40)
        self.assertEqual(sum(b['documents'] for b in retry['uploaded']), result['not_archived'])
        self.assertEqual(len(script.purge(self.store, limit=100, confirm=True)['purged']), result['not_archived'])

    def test_purge_needs_confirmation_and_is_idempotent(self):
        script.offload(self.store, limit=40)
        with self.assertRaisesRegex(Exception, 'confirm-purge'):
            script.purge(self.store, limit=100)
        self.assertEqual(self.table.rows, self.before)
        first = script.purge(self.store, limit=2, confirm=True)
        self.assertEqual(len(first['purged']), 2)
        rest = script.purge(self.store, limit=100, confirm=True)
        self.assertEqual(len(rest['purged']), 4)
        self.assertEqual(script.purge(self.store, limit=100, confirm=True)['purged'], [])
        stored = [d for _, d in self.table.rows.values()]
        self.assertTrue(all(ev.is_offloaded(d) for d in stored))
        self.assertLess(sum(len(ev.canonical(d)) for d in stored),
                        sum(len(ev.canonical(d)) for d in self.originals) / 5)
        ev._bundles.clear()
        verified = script.verify(self.store)
        self.assertEqual((verified['database_skeletons_checked'], verified['invalid_assets']), (6, []))
        ev._bundles.clear()
        restored = script.restore(self.store, limit=100)
        self.assertEqual(restored['restored'], 6)
        self.assertEqual({k: v[1] for k, v in self.table.rows.items()}, {k: v[1] for k, v in self.before.items()})

    def test_row_changed_after_reading_is_skipped(self):
        script.offload(self.store, limit=40)
        original_replace = self.table.replace

        def racing(identity, revision, new, *, offloaded):
            self.table.rows[identity][0] += 1  # another writer got there first
            return original_replace(identity, revision, new, offloaded=offloaded)
        with patch.object(script, 'replace_document', racing):
            result = script.purge(self.store, limit=100, confirm=True)
        self.assertEqual((result['purged'], result['changed_skipped']), ([], 6))
        self.assertFalse(any(ev.is_offloaded(d) for _, d in self.table.rows.values()))

    def test_public_state_change_stops_purge(self):
        script.offload(self.store, limit=40)

        def moving_state():
            moving_state.calls += 1
            return {'published': {'run_id': f'r{moving_state.calls}'}, 'reviews': {}}
        moving_state.calls = 0
        with patch.object(script, 'public_state', moving_state):
            with self.assertRaisesRegex(Exception, 'Public state'):
                script.purge(self.store, limit=1, confirm=True)

    def test_vacuum_plan_runs_smallest_rewrite_first(self):
        tables = {'a': {'total_bytes': 500, 'index_bytes': 10, 'live_after_bytes': 40},
                  'b': {'total_bytes': 300, 'index_bytes': 0, 'live_after_bytes': 200},
                  'c': {'total_bytes': 100, 'index_bytes': 0, 'live_after_bytes': 100}}
        plan = script.vacuum_plan(tables, 1000)
        self.assertEqual([s['table'] for s in plan['order']], ['a', 'c', 'b'])
        self.assertEqual(plan['database_bytes_after'], 1000 - 450 - 0 - 100)


class WorkflowContract(unittest.TestCase):
    def test_every_database_job_using_a_reader_installs_the_cipher(self):
        from scripts import check_architecture_contracts as contracts
        modules = contracts.evidence_hydrating_modules()
        for reader in ('adopt_kgrowth_session_file', 'capture_koreapost_preferred', 'collect_kgrowth_history_attachments',
                       'collect_kgrowth_history_sessions', 'collect_lp_history_bodies', 'prepare_lp_history_publication'):
            self.assertIn(reader, modules)
        self.assertEqual(contracts.check_evidence_cipher_installed(), [])
        jobs = contracts._workflow_jobs("on: push\njobs:\n  a:\n    steps:\n      - run: pip install 'psycopg[binary]==3.2.10'\n"
                                        "      - run: python3 services/lp/src/collect_lp_history_bodies.py\n  b:\n    x: 1\n")
        self.assertEqual(sorted(jobs), ['a', 'b'])
        self.assertIn('collect_lp_history_bodies', jobs['a'])


if __name__ == '__main__':
    unittest.main()
