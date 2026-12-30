"""A sealed copy before each save, and the manual restore, proven on an in-memory table and release."""
import copy
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'services/lp/src'))
sys.path.insert(0, str(ROOT / 'services/lp/tools'))

import lp_report_offload as off  # noqa: E402
import lp_state_snapshot as snap  # noqa: E402
import restore_lp_state as tool  # noqa: E402

KEY = bytes(range(32))


def state(run_id, label):
    # Korean text past 1 MiB so the restore's UTF-8 chunking crosses multibyte characters.
    data = {'programs': [{'id': f'p-{i}', 'title': f'{label} 출자사업 {i}'} for i in range(3)],
            '_lp_state_evidence': {'payload': '가나다라' * 300_000, 'label': label}}
    return data, {'index.html': f'<h1>{label}</h1>'}, run_id, f'2026-12-29 07:54:49+00:{len(label):02d}'


class FakeStore:
    """The release API calls lp_state_snapshot and ReleaseStore make, in memory."""

    def __init__(self, release_tag=snap.RELEASE_TAG):
        self.release_tag, self.repository = release_tag, 'owner/repo'
        self.assets, self.next_id, self.clock = {}, 1, 0

    def ensure_release(self):
        return {'id': 7, 'tag_name': self.release_tag}

    def upload(self, release_id, name, blob):
        if any(a['name'] == name for a in self.assets.values()):
            raise off.OffloadError('different asset already uploaded under this name')
        self.clock += 1
        self.assets[self.next_id] = {'id': self.next_id, 'name': name, 'blob': blob, 'size': len(blob),
                                     'created_at': f'2026-12-{self.clock:02d}T00:00:00Z'}
        self.next_id += 1
        return self.next_id - 1

    def find_asset(self, release_id, name):
        return next(({k: v for k, v in a.items() if k != 'blob'} for a in self.assets.values() if a['name'] == name), None)

    def download(self, asset_id, expected_bytes):
        return self.assets[asset_id]['blob'][:expected_bytes]

    def _json(self, method, path, payload=None, ok=(200,)):
        assert method == 'GET' and '/assets?' in path
        page = int(re.search(r'[?&]page=(\d+)', path).group(1))
        rows = [{k: v for k, v in a.items() if k != 'blob'} for a in self.assets.values()]
        return rows[(page - 1) * 100:page * 100]

    def _call(self, method, url, body=None, limit=None, extra=None, auth=True):
        assert method == 'DELETE'
        del self.assets[int(url.rsplit('/', 1)[1])]
        return 204, {}, b''


class FakeDatabase:
    """program_state id=1 behind the exact statements SqlStateTable sends; a failed
    transaction leaves the row as it was (psycopg's connection block rolls back)."""

    def __init__(self, row):
        self.row, self.statements = row, []

    def connect(self):
        return FakeConnection(self)

    def read_packed_state(self, conn, columns, verify_stored=False):
        assert columns == ('pages', 'run_id', 'updated_at') and verify_stored
        data, pages, run_id, updated_at = conn.row
        return copy.deepcopy(data), copy.deepcopy(pages), run_id, updated_at


class FakeConnection:
    def __init__(self, db):
        self.db, self.row, self.parts = db, copy.deepcopy(db.row), {}

    def __enter__(self):
        return self

    def __exit__(self, kind, value, trace):
        if kind is None:
            self.db.row = self.row  # commit
        return False

    def execute(self, sql, params=()):
        self.db.statements.append(sql)
        result = mock.Mock(rowcount=0)
        if sql.startswith('INSERT INTO pg_temp.lp_state_restore_parts'):
            field, seq, text = params
            assert len(text.encode('utf-8')) <= 1024 * 1024
            self.parts[(field, seq)] = text
        elif sql.startswith('WITH reassembled'):
            run_id, expected = params
            documents = [json.loads(''.join(t for (f, s), t in sorted(self.parts.items()) if f == field)) for field in (0, 1)]
            if self.row[2] == expected:
                self.row = (documents[0], documents[1], run_id, 'now()')
                result.rowcount = 1
        else:
            assert sql.startswith(('SET ', 'SELECT pg_advisory_xact_lock', 'CREATE TEMP TABLE')), sql
        return result


class Snapshot(unittest.TestCase):
    def test_a_copy_is_sealed_read_back_and_opens_to_the_same_state(self):
        store, row = FakeStore(), state('3aab319fce7853db093a3c9c', '12/29')
        taken = snap.take(row, store, KEY)
        names = sorted(a['name'] for a in store.assets.values())
        self.assertEqual(names, sorted([taken['asset_name'], taken['asset_name'][:-4] + '.json']))
        description = json.loads(next(a['blob'] for a in store.assets.values() if a['name'].endswith('.json')))
        self.assertEqual(set(description), {'version', 'codec', 'key_id', 'raw_sha256', 'raw_bytes',
                                            'blob_sha256', 'blob_bytes', 'asset_name'})  # nothing secret
        blob = next(a['blob'] for a in store.assets.values() if a['name'].endswith('.bin'))
        self.assertNotIn('가나다라'.encode(), blob)
        opened = snap.open_copy(store, taken['asset_name'], KEY)
        self.assertEqual((opened['data'], opened['pages'], opened['run_id']), row[:3])
        self.assertEqual(opened['fingerprint'], snap.fingerprint(*row[:3]))
        with self.assertRaises(snap.SnapshotError):
            snap.open_copy(store, taken['asset_name'], bytes(32))  # another key opens nothing

    def test_only_the_newest_seven_copies_stay_on_the_snapshot_release(self):
        store = FakeStore()
        for day in range(9):
            taken = snap.take(state(f'run{day:02d}', f'day{day}'), store, KEY)
        runs = sorted({snap._ASSET.fullmatch(a['name']).group(1) for a in store.assets.values()})
        self.assertEqual(runs, [f'run{d:02d}' for d in range(2, 9)])
        self.assertEqual(len(store.assets), 14)  # each copy keeps its description
        self.assertEqual([n.split('-')[1] for n in taken['pruned']], ['run01'])
        with self.assertRaises(snap.SnapshotError):
            snap.prune(FakeStore(release_tag='lp-report-archive'), 7)  # never another release


class Restore(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.saved = state('3aab319fce7853db093a3c9c', '12/29')
        self.asset = snap.take(self.saved, self.store, KEY)['asset_name']
        self.bad = state('badbadbadbadbadbadbadbad', '12/31 잘못 저장')
        self.db = FakeDatabase(self.bad)

    def run_tool(self, *argv):
        out = mock.patch('sys.stdout', new_callable=__import__('io').StringIO)
        with out as printed:
            code = tool.main(list(argv), connect=self.db.connect, store=self.store, key_loader=lambda: KEY,
                             read_packed_state=self.db.read_packed_state)
        return code, printed.getvalue()

    def test_show_then_restore_puts_the_copy_back_and_reads_it_back(self):
        code, printed = self.run_tool('--show')
        shown = json.loads(printed)
        self.assertEqual(code, 0)
        self.assertEqual(shown['stored']['run_id'], 'badbadbadbadbadbadbadbad')
        self.assertEqual([c['name'] for c in shown['copies']], [self.asset])
        self.assertNotIn('가나다라', printed)
        before = self.db.row
        code, printed = self.run_tool('--restore', self.asset, '--expect-fingerprint', shown['stored']['fingerprint'],
                                      '--confirm', 'restore-lp-state')
        self.assertEqual(code, 0, printed)
        self.assertEqual(self.db.row[:3], self.saved[:3])
        self.assertNotEqual(self.db.row, before)
        result = json.loads(printed)
        self.assertEqual(result['restored']['fingerprint'], snap.fingerprint(*self.saved[:3]))
        self.assertIn('SELECT pg_advisory_xact_lock(%s)', self.db.statements)
        self.assertNotIn('가나다라', printed)

    def test_wrong_fingerprint_word_or_copy_changes_nothing(self):
        current = snap.fingerprint(*self.bad[:3])
        for argv in (['--restore', self.asset, '--expect-fingerprint', '0' * 64, '--confirm', 'restore-lp-state'],
                     ['--restore', 'state-nope-0123456789abcdef.bin', '--expect-fingerprint', current,
                      '--confirm', 'restore-lp-state']):
            with self.subTest(argv=argv[1]):
                code, printed = self.run_tool(*argv)
                self.assertEqual(code, 1)
                self.assertIn('::error title=LP state restore stopped::', printed)
                self.assertEqual(self.db.row, self.bad)
        with self.assertRaises(SystemExit):
            self.run_tool('--restore', self.asset, '--expect-fingerprint', current, '--confirm', 'yes')
        self.assertEqual(self.db.row, self.bad)

    def test_a_read_back_that_differs_rolls_the_whole_restore_back(self):
        current = snap.fingerprint(*self.bad[:3])
        original = snap.SqlStateTable.replace

        def corrupt(table, data, pages, run_id, expected):
            original(table, {**data, 'programs': []}, pages, run_id, expected)

        with mock.patch.object(snap.SqlStateTable, 'replace', corrupt):
            code, printed = self.run_tool('--restore', self.asset, '--expect-fingerprint', current,
                                          '--confirm', 'restore-lp-state')
        self.assertEqual(code, 1)
        self.assertIn('read-back differs', printed)
        self.assertEqual(self.db.row, self.bad)

    def test_a_save_between_show_and_restore_is_not_overwritten(self):
        current = snap.fingerprint(*self.bad[:3])
        self.db.row = state('newernewernewernewer1234', '12/31 15:30 다음 저장')
        code, printed = self.run_tool('--restore', self.asset, '--expect-fingerprint', current,
                                      '--confirm', 'restore-lp-state')
        self.assertEqual(code, 1)
        self.assertEqual(self.db.row[2], 'newernewernewernewer1234')


class BeforeSave(unittest.TestCase):
    def setUp(self):
        import publish_lp_programs as publisher
        self.publisher = publisher

    def test_the_daily_save_stops_without_a_verified_copy(self):
        row = state('3aab319fce7853db093a3c9c', '12/29')
        with mock.patch.dict(os.environ, {'LP_STATE_SNAPSHOT': 'required', 'GITHUB_REPOSITORY': '',
                                          'LP_REPORT_RELEASE_TOKEN': ''}):
            with self.assertRaisesRegex(RuntimeError, 'keep existing publication'):
                self.publisher.snapshot_before_save(('r', []))
            broken = FakeStore()
            broken.download = lambda asset_id, size: b'not the copy'
            with self.assertRaisesRegex(RuntimeError, 'keep existing publication'):
                self.publisher.snapshot_before_save(('r', []), store=broken, key_loader=lambda: KEY,
                                                    read_row=lambda: row)
            taken = self.publisher.snapshot_before_save(('r', []), store=FakeStore(), key_loader=lambda: KEY,
                                                        read_row=lambda: row)
            self.assertEqual(taken['run_id'], row[2])
        with mock.patch.dict(os.environ, {'LP_STATE_SNAPSHOT': '', 'GITHUB_REPOSITORY': '', 'LP_REPORT_RELEASE_TOKEN': ''}):
            self.assertIsNone(self.publisher.snapshot_before_save(('r', [])))  # recovery and history import

    def test_the_copy_is_taken_before_the_write_transaction(self):
        source = (ROOT / 'services/lp/src/publish_lp_programs.py').read_text()
        body = source[source.index('def publish_prepared('):]
        self.assertLess(body.index('snapshot_before_save(revision)'), body.index('with connect() as conn:'))


class Workflows(unittest.TestCase):
    def test_daily_save_jobs_require_the_copy_and_restore_is_manual(self):
        collect = (ROOT / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        self.assertEqual(collect.count('LP_STATE_SNAPSHOT: required'), 2)  # collect and its Ubuntu stand-in
        restore = (ROOT / '.github/workflows/restore-lp-state.yml').read_text()
        head = restore.split('\njobs:\n')[0]
        self.assertIn('workflow_dispatch:', head)
        self.assertNotIn('schedule', head)
        self.assertIn('permissions:\n  contents: read', head)
        self.assertIn('group: lp-program-collection', head)
        self.assertIn("if: github.ref == 'refs/heads/main'", restore)
        self.assertIn('--confirm "$CONFIRM"', restore)
        self.assertIn('--expect-fingerprint "$EXPECT"', restore)


if __name__ == '__main__':
    unittest.main()
