"""The sealed copy before each save and the manual restore, proven on an in-memory table."""
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'services/lp/src'))
sys.path.insert(0, str(ROOT / 'services/lp/tools'))

import lp_state_snapshot as snap  # noqa: E402
import lp_state_copy as tool  # noqa: E402

KEY = bytes(range(32))
SECRET_TEXT = '가나다라 공고 본문'


def state(run_id, label, programs=3):
    # Korean text past 1 MiB so the restore's UTF-8 chunking crosses multibyte characters.
    data = {'programs': [{'id': f'p-{i}', 'title': f'{label} 출자사업 {i}'} for i in range(programs)],
            '_lp_state_evidence': {'payload': SECRET_TEXT * 60_000, 'label': label}}
    return data, {'index.html': f'<h1>{label}</h1>'}, run_id, '2026-12-29 07:54:49+00'


class FakeDatabase:
    """program_state id=1 behind the exact statements SqlStateTable and the tool send; a failed
    transaction leaves the row as it was (psycopg's connection block rolls back)."""

    def __init__(self, row, updated=None):
        self.row, self.statements = row, []
        self.updated = updated or datetime(2026, 12, 29, 7, 54, tzinfo=timezone.utc)

    def connect(self):
        return FakeConnection(self)

    def read_packed_state(self, conn, columns, verify_stored=False):
        assert columns == ('pages', 'run_id', 'updated_at') and verify_stored
        return copy.deepcopy(conn.row) if conn.row else None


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
        elif sql.startswith('SELECT updated_at'):
            result.fetchone = lambda: (self.db.updated,)
        elif sql.startswith('SELECT run_id'):
            result.fetchone = lambda: (self.row[2],) if self.row else None
        else:
            assert sql.startswith(('SET ', 'SELECT pg_advisory_xact_lock', 'CREATE TEMP TABLE')), sql
        return result


class Copy(unittest.TestCase):
    def test_a_copy_opens_to_the_same_state_and_shows_only_counts_and_fingerprints(self):
        row = state('3aab319fce7853db093a3c9c', '12/29')
        with tempfile.TemporaryDirectory() as folder:
            card, run = snap.take(row, KEY, folder)
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ['state.json', 'state.sealed'])
            shown = (Path(folder) / 'state.json').read_text()
            self.assertEqual(set(json.loads(shown)), {'kind', 'programs', 'state_fingerprint', 'sealed_sha256', 'key_id'})
            self.assertEqual(json.loads(shown)['programs'], 3)
            for clear in (row[2], '출자사업', SECRET_TEXT, '12/29'):
                self.assertNotIn(clear, shown)
            sealed = (Path(folder) / 'state.sealed').read_bytes()
            self.assertNotIn(SECRET_TEXT.encode(), sealed)
            self.assertNotIn(row[2].encode(), sealed)
            opened = snap.open_sealed(sealed, card, KEY)
            self.assertEqual((opened['data'], opened['pages'], opened['run_id']), row[:3])
            self.assertEqual(run, row[2])
            with self.assertRaises(snap.SnapshotError):
                snap.open_sealed(sealed, card, bytes(32))  # another key opens nothing
            with self.assertRaises(snap.SnapshotError):
                snap.open_sealed(sealed[:-1] + bytes([sealed[-1] ^ 1]), {**card, 'sealed_sha256': snap._sha(
                    sealed[:-1] + bytes([sealed[-1] ^ 1]))}, KEY)  # a changed byte fails the seal

    def test_the_kept_copy_must_equal_the_copy_made_before_the_save_may_write(self):
        db = FakeDatabase(state('3aab319fce7853db093a3c9c', '12/29'))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            local = root / 'local.json'
            out = io.StringIO()
            with mock.patch('sys.stdout', out):
                self.assertEqual(run(db, 'seal', '--out', root / 'made', '--local', local), 0)
            self.assertFalse(json.loads(local.read_text())['confirmed'])
            self.assertNotIn('3aab319f', out.getvalue())
            (root / 'back').mkdir()
            for name in ('state.sealed', 'state.json'):
                (root / 'back' / name).write_bytes((root / 'made' / name).read_bytes())
            (root / 'back' / 'state.sealed').write_bytes(b'cut')
            self.assertEqual(run(db, 'confirm', '--made', root / 'made', '--back', root / 'back', '--local', local), 1)
            self.assertFalse(json.loads(local.read_text())['confirmed'])
            (root / 'back' / 'state.sealed').write_bytes((root / 'made' / 'state.sealed').read_bytes())
            self.assertEqual(run(db, 'confirm', '--made', root / 'made', '--back', root / 'back', '--local', local), 0)
            self.assertTrue(json.loads(local.read_text())['confirmed'])


def run(db, *argv):
    return tool.main([str(a) for a in argv], connect=db.connect, key_loader=lambda: KEY,
                     read_packed_state=db.read_packed_state, now=datetime(2026, 12, 31, 3, tzinfo=timezone.utc))


class Restore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved = state('3aab319fce7853db093a3c9c', '12/29')
        snap.take(self.saved, KEY, self.root / 'from')
        self.bad = state('badbadbadbadbadbadbadbad', '12/31 잘못 저장', programs=2)
        self.db = FakeDatabase(self.bad)
        self.local = self.root / 'local.json'

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, *argv):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            code = run(self.db, *argv)
        return code, out.getvalue()

    def preview(self):
        code, printed = self.call('preview', '--copy', self.root / 'from')
        self.assertEqual(code, 0, printed)
        return json.loads(printed), printed

    def seal_current(self):
        self.assertEqual(self.call('seal', '--out', self.root / 'pre', '--local', self.local)[0], 0)
        self.assertEqual(self.call('confirm', '--made', self.root / 'pre', '--back', self.root / 'pre',
                                   '--local', self.local)[0], 0)

    def restore(self, fingerprint, token, word='restore-lp-state'):
        return self.call('restore', '--copy', self.root / 'from', '--expect-fingerprint', fingerprint,
                         '--token', token, '--confirm', word, '--local', self.local)

    def test_preview_then_restore_puts_the_copy_back_after_sealing_what_it_replaces(self):
        shown, printed = self.preview()
        self.assertEqual(self.db.row, self.bad)  # preview changes nothing
        self.assertEqual((shown['programs_now'], shown['programs_after'], shown['programs_added'],
                          shown['programs_removed'], shown['programs_changed']), (2, 3, 1, 0, 2))
        for clear in ('badbad', '3aab319f', '출자사업', SECRET_TEXT):
            self.assertNotIn(clear, printed)
        self.seal_current()
        code, printed = self.restore(shown['stored_fingerprint'], shown['token'])
        self.assertEqual(code, 0, printed)
        self.assertEqual(self.db.row[:3], self.saved[:3])
        self.assertIn('SELECT pg_advisory_xact_lock(%s)', self.db.statements)
        self.assertNotIn('3aab319f', printed)
        # The state it replaced is kept and opens to exactly that state.
        sealed, card = snap.read_copy(self.root / 'pre')
        self.assertEqual(snap.open_sealed(sealed, card, KEY)['run_id'], self.bad[2])

    def test_no_preview_wrong_fingerprint_word_or_missing_pre_restore_copy_changes_nothing(self):
        shown, _ = self.preview()
        cases = [('no pre-restore copy', lambda: self.restore(shown['stored_fingerprint'], shown['token']))]
        for name, act in cases:
            code, printed = act()
            self.assertEqual(code, 1, name)
            self.assertIn('no confirmed copy', printed)
        self.seal_current()
        for name, args in (('no preview', (shown['stored_fingerprint'], '0' * 16)),
                           ('wrong fingerprint', ('0' * 64, shown['token'])),
                           ('wrong word', (shown['stored_fingerprint'], shown['token'], 'yes'))):
            with self.subTest(name):
                code, printed = self.restore(*args)
                self.assertEqual(code, 1)
                self.assertIn('::error title=LP state copy stopped::', printed)
                self.assertEqual(self.db.row, self.bad)

    def test_a_read_back_that_differs_rolls_the_whole_restore_back(self):
        shown, _ = self.preview()
        self.seal_current()
        original = snap.SqlStateTable.replace

        def corrupt(table, data, pages, run_id, expected):
            original(table, {**data, 'programs': []}, pages, run_id, expected)

        with mock.patch.object(snap.SqlStateTable, 'replace', corrupt):
            code, printed = self.restore(shown['stored_fingerprint'], shown['token'])
        self.assertEqual(code, 1)
        self.assertIn('read-back differs', printed)
        self.assertEqual(self.db.row, self.bad)

    def test_a_save_after_the_preview_is_not_overwritten(self):
        shown, _ = self.preview()
        self.seal_current()
        self.db.row = state('newernewernewernewer1234', '12/31 15:30 다음 저장')
        code, _ = self.restore(shown['stored_fingerprint'], shown['token'])
        self.assertEqual(code, 1)
        self.assertEqual(self.db.row[2], 'newernewernewernewer1234')


class BeforeSave(unittest.TestCase):
    def setUp(self):
        import publish_lp_programs as publisher
        self.publisher = publisher

    def conn(self, run_id):
        return mock.Mock(execute=lambda sql, *a: mock.Mock(fetchone=lambda: (run_id,)))

    def test_the_daily_save_writes_only_over_the_run_a_confirmed_copy_is_of(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / 'local.json'
            env = {'LP_STATE_SNAPSHOT': 'required', 'LP_STATE_COPY_LOCAL': str(local)}
            with mock.patch.dict(os.environ, env):
                with self.assertRaisesRegex(RuntimeError, 'No confirmed state copy'):
                    self.publisher.check_state_copy(self.conn('r1'))
                local.write_text(json.dumps({'run_id': 'r1', 'state_fingerprint': 'f' * 64, 'confirmed': False}))
                with self.assertRaisesRegex(RuntimeError, 'No confirmed state copy'):
                    self.publisher.check_state_copy(self.conn('r1'))
                local.write_text(json.dumps({'run_id': 'r1', 'state_fingerprint': 'f' * 64, 'confirmed': True}))
                with self.assertRaisesRegex(RuntimeError, 'changed after its copy'):
                    self.publisher.check_state_copy(self.conn('r2'))
                self.assertEqual(self.publisher.check_state_copy(self.conn('r1')), 'f' * 64)
        with mock.patch.dict(os.environ, {'LP_STATE_SNAPSHOT': ''}):
            self.assertIsNone(self.publisher.check_state_copy(self.conn('r1')))  # recovery, history import

    def test_the_check_runs_inside_the_write_transaction_after_the_lock(self):
        source = (ROOT / 'services/lp/src/publish_lp_programs.py').read_text()
        body = source[source.index('def publish_prepared('):]
        self.assertLess(body.index('pg_advisory_xact_lock'), body.index('check_state_copy(conn)'))
        self.assertLess(body.index('check_state_copy(conn)'), body.index('store_public_state(conn'))


class Age(unittest.TestCase):
    def test_more_than_two_weekdays_without_a_save_is_an_error(self):
        out = io.StringIO()
        db = FakeDatabase(state('r', 'x'), updated=datetime(2026, 12, 25, 6, 58, tzinfo=timezone.utc))
        with mock.patch('sys.stdout', out):
            code = run(db, 'age', '--max-business-days', '2')
        self.assertEqual(code, 1)  # 12/25 Fri -> 12/31 Thu: 4 weekdays
        self.assertIn('::error title=LP 저장 4 영업일째 멈춤::', out.getvalue())
        self.assertNotIn('2026-12-25', out.getvalue())
        db.updated = datetime(2026, 12, 29, 7, 54, tzinfo=timezone.utc)
        with mock.patch('sys.stdout', io.StringIO()):
            self.assertEqual(run(db, 'age', '--max-business-days', '2'), 0)
        self.assertEqual(tool.business_days_between(datetime(2027, 1, 1).date(), datetime(2027, 1, 4).date()), 1)


class Workflows(unittest.TestCase):
    def test_both_save_jobs_keep_and_confirm_a_copy_before_saving(self):
        text = (ROOT / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        for job in (text[text.index('  collect:\n'):text.index('  collect-fallback:\n')],
                    text[text.index('  collect-fallback:\n'):]):
            order = [job.index(step) for step in ('Seal the stored state before saving', 'Keep the sealed copy for 14 days',
                                                  'Read the kept copy back', 'Confirm the kept copy before saving',
                                                  'Store evidence and publish verified pages')]
            self.assertEqual(order, sorted(order))
            self.assertIn('retention-days: 14', job)
            self.assertIn('LP_STATE_COPY_LOCAL: /tmp/lp-state-copy.local.json', job)
            self.assertIn('lp_state_copy.py age --max-business-days 2', job)
        self.assertNotIn('releases/assets', text)

    def test_restore_is_manual_previewed_and_keeps_what_it_replaces(self):
        text = (ROOT / '.github/workflows/restore-lp-state.yml').read_text()
        head = text.split('\njobs:\n')[0]
        self.assertIn('workflow_dispatch:', head)
        self.assertNotIn('schedule', head)
        self.assertIn('permissions:\n  contents: read\n  actions: read\n', head)
        self.assertIn('group: lp-program-collection', head)
        self.assertIn("if: github.ref == 'refs/heads/main'", text)
        order = [text.index(s) for s in ('Seal the state this restore replaces', 'Keep it for 14 days',
                                         'Confirm the kept copy before restoring', 'Restore the copy')]
        self.assertEqual(order, sorted(order))
        restore_step = text[text.index('Restore the copy'):]
        self.assertIn('SUPABASE_DB_URL: ${{ secrets.SUPABASE_DB_URL }}', restore_step)
        self.assertEqual(text.count('SUPABASE_DB_URL: ${{ secrets.SUPABASE_DB_URL }}'), 1)  # only the restore step may write


if __name__ == '__main__':
    unittest.main()
