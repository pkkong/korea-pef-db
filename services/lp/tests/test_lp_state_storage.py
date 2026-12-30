import base64
import copy
import gzip
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from services.lp.src import lp_state_storage as s


class StateStorageTests(unittest.TestCase):
    def setUp(self):
        self.state = {'programs': [{'id': 'one', 'amount': 0}], 'review_outcomes': [False, None],
                      'other': '그대로', **{key: [{'body': '원문\\u0000\n' * 1000,
                        'zero': 0, 'flag': False, 'null': None}] for key in s.EVIDENCE_KEYS}}

    def test_legacy_roundtrip_sql_fields_and_idempotence(self):
        before = copy.deepcopy(self.state)
        packed = s.pack_state(self.state)
        self.assertEqual(s.unpack_state(self.state), before)
        self.assertEqual(self.state, before)
        self.assertEqual(s.unpack_state(packed), before)
        self.assertEqual(s.pack_state(packed), packed)
        self.assertEqual(s.unpack_state(s.unpack_state(packed)), before)
        self.assertEqual(packed['programs'], before['programs'])
        self.assertEqual(packed['review_outcomes'], before['review_outcomes'])
        self.assertLess(len(json.dumps(packed)), len(json.dumps(before)) / 5)
        packed['programs'][0]['amount'] = 7
        packed['review_outcomes'] = ['changed']
        restored = s.unpack_state(packed)
        self.assertEqual(restored['programs'][0]['amount'], 7)
        self.assertEqual(restored['review_outcomes'], ['changed'])
        for key in s.EVIDENCE_KEYS:
            self.assertEqual(restored[key], before[key])

    def test_all_evidence_value_types_remain_lossless(self):
        for value in [0, False, None, [], {}, '한국어', 1.5]:
            data = {'tracked_notices': value}
            self.assertEqual(s.unpack_state(s.pack_state(data)), data)

    def _with_raw(self, raw, blob=None):
        packed = s.pack_state(self.state)
        blob = gzip.compress(raw, mtime=0) if blob is None else blob
        packed[s.MARKER].update(raw_bytes=len(raw), raw_sha256=hashlib.sha256(raw).hexdigest(),
            gzip_bytes=len(blob), gzip_sha256=hashlib.sha256(blob).hexdigest(),
            payload=base64.b64encode(blob).decode())
        return packed

    def test_corruption_unknown_marker_overlap_and_bounds_fail_closed(self):
        packed = s.pack_state(self.state)
        for field, value in [('version', 2), ('version', True), ('codec', 'other'),
                             ('raw_sha256', '0' * 64), ('gzip_sha256', '0' * 64),
                             ('raw_bytes', 1), ('gzip_bytes', s.MAX_COMPRESSED_BYTES + 1),
                             ('payload', '!'), ('raw_bytes', s.MAX_RAW_BYTES + 1)]:
            bad = copy.deepcopy(packed); bad[s.MARKER][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                s.unpack_state(bad)
        bad = copy.deepcopy(packed); bad['tracked_notices'] = []
        with self.assertRaises(ValueError): s.unpack_state(bad)
        for bad in [{s.MARKER: None}, {s.MARKER: {}}, {'number': float('nan')}]:
            with self.assertRaises(ValueError): s.pack_state(bad)
        for raw in [b'{"programs":[]}', b'{"tracked_notices":NaN}',
                    b'{"tracked_notices":[],"tracked_notices":[]}', b'{}', b'[]']:
            with self.assertRaises(ValueError): s.unpack_state(self._with_raw(raw))
        raw = b'{"tracked_notices":[]}'
        for blob in [gzip.compress(raw) + gzip.compress(b'{}'), gzip.compress(raw)[:-1]]:
            with self.assertRaises(ValueError): s.unpack_state(self._with_raw(raw, blob))
        with patch.object(s, 'MAX_RAW_BYTES', 10), self.assertRaises(ValueError): s.pack_state(self.state)
        with patch.object(s, 'MAX_COMPRESSED_BYTES', 10), self.assertRaises(ValueError): s.pack_state(self.state)

    def test_sql_writer_only_packs_parameter_and_baseline_restores(self):
        from services.lp.tests.test_lp_program_publish import store_public_state
        from publish_lp_programs import baseline
        conn = Mock()
        before = copy.deepcopy(self.state)
        with patch('publish_lp_programs.publication_phase'):
            store_public_state(conn, self.state, {'index.html': 'unchanged'}, 'r')
        data_parts = [c.args[1][2] for c in conn.execute.call_args_list
                      if 'INSERT INTO pg_temp.lp_program_state_parts' in c.args[0] and c.args[1][0] == 0]
        packed = json.loads(''.join(data_parts))
        self.assertIn(s.MARKER, packed)
        self.assertEqual(self.state, before)
        from services.lp.tests import state_reads
        conn = Mock()
        conn.execute.side_effect = lambda sql, params=None: Mock(**{
            'fetchone.return_value': state_reads.answer(sql, params, packed) if state_reads.is_state_read(sql) else None,
            'fetchall.return_value': []})
        hydrated = baseline(conn)
        self.assertEqual(hydrated, {**before, 'review_decisions': []})

    def test_writer_rejects_failed_roundtrip_before_any_sql_write(self):
        from services.lp.tests.test_lp_program_publish import store_public_state
        conn = Mock()
        with patch('publish_lp_programs.unpack_state', return_value={}), self.assertRaisesRegex(ValueError, 'differs'):
            store_public_state(conn, self.state, {'index.html': 'unchanged'}, 'r')
        conn.execute.assert_not_called()

    def test_next_prepare_preserves_previous_only_sources_and_review(self):
        from services.lp.tests.test_lp_program_publish import SRC, prepare
        from services.lp.tests.test_lp_notice_terms import official
        current = json.loads((SRC.parents[2] / 'data/lp_programs_pilot.json').read_text())
        program = next(p for p in current['programs'] if p['institution_id'] == 'kgrowth')
        report = {'checked_at': '2026-09-21', 'notices': [{'source_id': '1047', 'title': '공고',
            'date': '2026-09-21', 'body': '본문', 'url': 'https://www.kgrowth.or.kr/notice_view.asp?idx=1047'}],
            'programs': [copy.deepcopy(program)]}
        notice = official('운용방식: 국내 블라인드 PEF 공개모집', title='2026년 국내 신규전략 PEF 선정 공고')
        notice['sha256'] = 'a' * 64
        first_report = {**report, 'priority_sources': {'koreapost': {'notices': [notice], 'holds': []}}}
        previous, _ = prepare(current, first_report)
        expected, pages = prepare(previous, report)
        actual, actual_pages = prepare(s.unpack_state(s.pack_state(previous)), report)
        self.assertEqual(actual, expected)
        self.assertEqual(actual_pages, pages)
        self.assertIn(notice['url'], [n['url'] for n in actual['priority_notices']])


class EvidenceCacheTests(unittest.TestCase):
    """read_packed_state returns exactly ``SELECT data`` while the ~55MB payload
    comes from the sealed Actions-cache copy only when its checksum matches."""

    def setUp(self):
        import tempfile
        from services.lp.tests import state_reads
        self.answer, self.is_state_read = state_reads.answer, state_reads.is_state_read
        self.folder = Path(tempfile.mkdtemp()) / 'cache'
        self.key = bytes(range(32))
        self.state = {'programs': [{'id': 'one'}], 'tracked_notices': [{'body': '원문' * 500}]}
        self.packed = s.pack_state(self.state)
        self.sql = []
        self.stored_sha = None

    def conn(self, packed, *rest, key=None, source=None):
        keys = [(key or self.key,)] if key is not False else []
        conn = Mock()
        def execute(sql, params=None):
            self.sql.append(sql)
            if sql.startswith('SELECT to_regclass'):
                return Mock(**{'fetchone.return_value': (bool(keys),)})
            if 'key_material' in sql:
                return Mock(**{'fetchall.return_value': keys})
            if sql.startswith('SELECT encode(sha256('):
                return Mock(**{'fetchone.return_value': (self.stored_sha or packed[s.MARKER]['gzip_sha256'],)})
            chosen = source(sql) if source else packed
            return Mock(**{'fetchone.return_value': self.answer(sql, params, chosen, *rest)})
        conn.execute.side_effect = execute
        return conn

    def payload_reads(self):
        return sum(q.startswith("SELECT data->%s->>'payload'") for q in self.sql)

    def loader(self, key=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return lambda: (None, 'no_key') if key is False else (AESGCM(key or self.key), None)

    def read(self, packed=None, columns=(), *rest, key=None, verify_stored=False):
        with patch.dict('os.environ', {s.CACHE_ENV: str(self.folder)}):
            return s.read_packed_state(self.conn(packed or self.packed, *rest, key=key), columns,
                                       verify_stored=verify_stored, cipher_loader=self.loader(key))

    def copy_path(self, packed=None):
        return self.folder / f"{(packed or self.packed)[s.MARKER]['gzip_sha256']}.bin"

    def test_miss_reads_the_database_once_then_the_sealed_copy_serves_the_same_state(self):
        first = self.read(None, ('run_id',), 'run-1')
        self.assertEqual(first, (self.packed, 'run-1'))
        self.assertEqual(self.payload_reads(), 1)
        sealed = self.copy_path().read_bytes()
        self.assertTrue(sealed.startswith(s.SEAL_MAGIC))
        self.assertNotIn(self.packed[s.MARKER]['payload'][:64].encode(), sealed)
        self.assertEqual(s.updated_mark(self.folder).read_text(), self.packed[s.MARKER]['gzip_sha256'])
        s.updated_mark(self.folder).unlink()
        second = self.read(None, ('run_id',), 'run-1')
        self.assertEqual(second, first)
        self.assertEqual(self.payload_reads(), 1)
        self.assertFalse(s.updated_mark(self.folder).exists())
        self.assertEqual(s.unpack_state(second[0]), self.state)

    def test_tampered_foreign_key_or_stale_copies_are_never_used(self):
        self.read()
        path = self.copy_path()
        sealed = bytearray(path.read_bytes()); sealed[-1] ^= 1
        path.write_bytes(bytes(sealed))
        self.assertEqual(self.read()[0], self.packed)
        self.assertEqual(self.payload_reads(), 2)
        path.unlink()
        self.read(key=bytes(32))  # sealed under another key
        self.assertEqual(self.read()[0], self.packed)
        self.assertEqual(self.payload_reads(), 4)
        newer = s.pack_state({**self.state, 'tracked_notices': [{'body': '새 원문'}]})
        self.assertEqual(self.read(newer)[0], newer)
        self.assertEqual(self.payload_reads(), 5)

    def test_without_key_or_folder_nothing_is_cached_and_the_result_is_unchanged(self):
        self.assertEqual(self.read(key=False), (self.packed,))
        self.assertFalse(self.folder.exists())
        with patch.dict('os.environ', {s.CACHE_ENV: ''}):
            self.assertEqual(s.read_packed_state(self.conn(self.packed)), (self.packed,))
            self.assertFalse(s.remember_evidence(self.packed, conn=self.conn(self.packed)))
        self.assertFalse(any('key_material' in q for q in self.sql[-3:]))
        self.sql.clear()
        plain = {'programs': []}
        self.assertEqual(self.read(plain, ('pages',), {'index.html': 'x'}), (plain, {'index.html': 'x'}))
        self.assertEqual(self.payload_reads(), 0)
        with self.assertRaises(ValueError):
            s.read_packed_state(self.conn(self.packed), ('data; DROP',))

    def test_payload_replaced_between_the_two_reads_fails_closed(self):
        newer = s.pack_state({**self.state, 'tracked_notices': [{'body': '새 원문'}]})
        conn = self.conn(None, source=lambda sql: self.packed if sql.startswith('SELECT data - %s') else newer)
        with patch.dict('os.environ', {s.CACHE_ENV: str(self.folder)}), self.assertRaises(ValueError):
            s.read_packed_state(conn)

    def test_publication_leaves_its_new_evidence_for_the_next_reader(self):
        from services.lp.tests.test_lp_program_publish import store_public_state
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        with patch.dict('os.environ', {s.CACHE_ENV: str(self.folder)}), \
             patch('publish_lp_programs.publication_phase'), \
             patch('publish_lp_programs._state_cache_cipher', return_value=AESGCM(self.key)):
            store_public_state(Mock(), self.state, {'index.html': 'x'}, 'r')
        self.assertEqual(self.read()[0], self.packed)
        self.assertEqual(self.payload_reads(), 0)

    def test_key_is_never_read_on_the_callers_connection_and_failure_is_a_miss(self):
        self.read()
        self.assertFalse(any('key_material' in q or 'to_regclass' in q for q in self.sql))
        self.sql.clear()
        with patch.dict('os.environ', {s.CACHE_ENV: str(self.folder)}):
            row = s.read_packed_state(self.conn(self.packed), cipher_loader=lambda: (None, 'key_read_failed:OperationalError'))
        self.assertEqual(row, (self.packed,))
        self.assertEqual(self.payload_reads(), 1)
        self.assertEqual(s.last_cache_event(), {'cache': 'miss', 'reason': 'key_read_failed:OperationalError',
                                                'payload_bytes': len(self.packed[s.MARKER]['payload']), 'saved': False})

    def test_load_cache_cipher_turns_any_connection_failure_into_a_reason(self):
        import sys, types
        broken = types.ModuleType('psycopg')
        def connect(*args, **kwargs):
            raise ConnectionError('pooler down')
        broken.connect = connect
        with patch.dict('os.environ', {s.DB_URL_ENV: ''}):
            self.assertEqual(s.load_cache_cipher(), (None, 'no_database_url'))
        with patch.dict('os.environ', {s.DB_URL_ENV: 'postgresql://example'}), patch.dict(sys.modules, {'psycopg': broken}):
            self.assertEqual(s.load_cache_cipher(), (None, 'key_read_failed:ConnectionError'))

    def test_hit_and_miss_are_logged_without_payload_or_key(self):
        import contextlib, io
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            self.read()
            self.read()
        events = [json.loads(line)['lp_state_evidence_cache'] for line in log.getvalue().splitlines()]
        self.assertEqual([e['cache'] for e in events], ['miss', 'hit'])
        self.assertEqual(events[0]['reason'], 'no_matching_copy')
        self.assertTrue(events[0]['saved'])
        self.assertNotIn(self.packed[s.MARKER]['payload'][:32], log.getvalue())
        self.assertEqual(s.last_cache_event()['cache'], 'hit')
        s.read_packed_state(self.conn({'programs': []}))
        self.assertEqual(s.last_cache_event(), {})  # no stale outcome for a state without evidence

    def test_readback_hit_has_the_database_hash_its_stored_payload(self):
        self.read()
        self.sql.clear()
        self.assertEqual(self.read(verify_stored=True)[0], self.packed)
        self.assertEqual(self.payload_reads(), 0)
        self.assertTrue(any(q.startswith('SELECT encode(sha256(') for q in self.sql))
        self.stored_sha = '0' * 64
        with self.assertRaises(ValueError):
            self.read(verify_stored=True)

    def test_cache_keeps_only_the_latest_payloads(self):
        with patch.dict('os.environ', {s.CACHE_ENV: str(self.folder)}):
            for n in range(s.CACHE_KEEP + 2):
                self.assertTrue(s.remember_evidence(s.pack_state({'tracked_notices': [n]}), conn=self.conn(None)))
        self.assertEqual(len(list(self.folder.glob('*.bin'))), s.CACHE_KEEP)


class EvidenceCacheWorkflowContract(unittest.TestCase):
    """Each state-reading job restores the sealed copy first, gives the cache
    path only to its reading steps, has the cipher and saves only new copies."""
    ROOT = Path(__file__).resolve().parents[3] / '.github' / 'workflows'
    JOBS = {'collect-kgrowth-programs.yml': 3,  # load baseline, seal the pre-save copy, save
            'verify-lp-history-import.yml': 1,
            'publish-lp-history-import.yml': 1}

    def test_restore_env_cipher_and_conditional_save(self):
        for name, readers in self.JOBS.items():
            whole = (self.ROOT / name).read_text()
            # collect and its Ubuntu stand-in collect-fallback are checked as separate jobs.
            if '  collect-fallback:\n' in whole:
                cut = [whole.index('  collect:\n'), whole.index('  collect-fallback:\n'), len(whole)]
                jobs = [whole[cut[0]:cut[1]], whole[cut[1]:cut[2]]]
            else:
                jobs = [whole]
            for at, text in enumerate(jobs):
                with self.subTest(workflow=name, job=at):
                    restore = text.index('uses: actions/cache/restore@v4\n        with:\n          path: .lp-state-evidence')
                    env = [i for i in range(len(text)) if text.startswith('          LP_STATE_EVIDENCE_CACHE: ', i)]
                    self.assertEqual(len(env), readers)
                    self.assertNotIn('\n      LP_STATE_EVIDENCE_CACHE', text)
                    self.assertTrue(all(restore < i for i in env))
                    self.assertIn("'cryptography==44.0.0'", text)
                    save = text.index('uses: actions/cache/save@v4')
                    self.assertGreater(save, max(env))
                    self.assertIn("if: always() && hashFiles('.lp-state-evidence.updated') != ''", text[save - 200:save])
                    self.assertIn('key: lp-state-evidence-${{ github.run_id }}-${{ github.run_attempt }}', text[save:])

if __name__ == '__main__': unittest.main()
