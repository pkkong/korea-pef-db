"""The no-save rehearsal: reads only, stops before the save, and keeps the artifacts free of content."""
import json
import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'services/lp/tools'))

import rehearse_lp_publication as rehearsal  # noqa: E402

NOTICE_TEXT = '본문 문장: 출자 예정 금액 1,000억원 (공고 원문)'

FAKE_PUBLISHER = textwrap.dedent('''
    import hashlib, json, sys
    from datetime import datetime, timezone
    import psycopg

    SAVED = []
    STORED = {'programs': [{'id': 'kdb-2026', 'title': 'KDB', 'deadline': '2026-12-01'}]}

    def connect():
        return psycopg.connect('postgresql://fake')

    def publication_revision(conn):
        conn.execute('SELECT run_id, updated_at FROM lp_program_private.program_state WHERE id=1').fetchone()
        return (MODE.get('run', 'run-1'), 'at'), []

    def baseline(conn, review_decisions=None):
        conn.execute('SELECT data FROM lp_program_private.program_state WHERE id=1').fetchone()
        return {**json.loads(json.dumps(STORED)), 'review_decisions': review_decisions}

    def baseline_publication(state):
        return {'run_id': state[0], 'updated_at': str(state[1])}

    def read_exported_baseline(path, revision_path, revision):
        receipt = json.loads(revision_path.read_bytes())
        raw = path.read_bytes()
        if receipt['publication'] != baseline_publication(revision[0]) or hashlib.sha256(raw).hexdigest() != receipt['sha256']:
            return None
        return json.loads(raw)

    def prepare(current, report, **kwargs):
        programs = [dict(p, amount='1,000억원', checked_at=report['checked_at']) for p in current['programs']]
        programs += [{'id': 'new-2027', 'title': 'NEW'}]
        MODE.get('change', lambda p: None)(programs)
        data = {'programs': programs, 'kept_previous_facts': MODE.get('kept', [{'program_id': 'kdb-2026', 'field': 'deadline',
                'since': '2026-12-29', 'value': 'SECRET-VALUE'}]),
                'institution_collection_holds': [{'stage': 'institution_unread', 'institution_id': 'ktcu',
                'error': report['notices'][0]['body']}], **MODE.get('data', {})}
        pages = {'lp/index.html': '<p>' + report['notices'][0]['body'] + '</p>', 'lp/kdb-2026.html': 'kdb-2026',
                 'lp/about.html': MODE.get('about', 'about')}
        return data, pages

    def prepare_publication(report, exported_baseline=None):
        with connect() as conn:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            conn.execute("SET LOCAL statement_timeout='120s'")
            revision = publication_revision(conn)
            MODE.get('extra', lambda c: None)(conn)
            current = read_exported_baseline(*exported_baseline, revision) if exported_baseline else None
        data, pages = prepare(current or STORED, report)
        return data, pages, revision

    def publish_prepared(report, data, pages, revision, institution, *a, **k):
        SAVED.append(True)
        with connect() as conn:
            conn.execute('INSERT INTO lp_program_private.program_state VALUES (1)')

    MODE = {}

    def main():
        args = sys.argv[1:]
        report = json.load(open(args[args.index('--collection') + 1]))
        report['checked_at'] = datetime.now(timezone.utc).isoformat()
        i = args.index('--reuse-baseline')
        from pathlib import Path
        data, pages, revision = prepare_publication(report, exported_baseline=(Path(args[i + 1]), Path(args[i + 2])))
        publish_prepared(report, data, pages, revision, 'multi_lp')
''')


class FakeConnection:
    tables_it_can_change = 0
    identity = ('run-1', 1, 'a' * 64)

    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.log.append(sql)
        if sql == rehearsal.ACCOUNT_SQL:
            return types.SimpleNamespace(fetchone=lambda: (False, False, FakeConnection.tables_it_can_change))
        if sql == rehearsal.IDENTITY_SQL:
            return types.SimpleNamespace(fetchone=lambda: FakeConnection.identity)
        if sql.startswith('SHOW default_transaction_read_only'):
            return types.SimpleNamespace(fetchone=lambda: ('off',))
        return types.SimpleNamespace(fetchone=lambda: ({},))

    def cursor(self):
        raise AssertionError('the guard must refuse cursor()')


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'code/services/lp/src').mkdir(parents=True)
        (root / 'code/services/lp/src/publish_lp_programs.py').write_text(FAKE_PUBLISHER)
        (root / 'inputs').mkdir()
        (root / 'inputs/kgrowth-collection.json').write_text(json.dumps({'notices': [{'body': NOTICE_TEXT}]}))
        self.root, self.log = root, []
        fake = types.ModuleType('psycopg')
        fake.connect = lambda *a, **k: FakeConnection(self.log)
        self.saved_modules = {name: sys.modules.get(name) for name in ('psycopg', 'publish_lp_programs')}
        sys.modules['psycopg'] = fake
        sys.modules.pop('publish_lp_programs', None)
        self.saved_path, self.saved_argv = list(sys.path), list(sys.argv)
        self.saved_env = {k: rehearsal.os.environ.get(k) for k in ('LP_SUPABASE_DB_URL', 'SUPABASE_DB_URL')}
        rehearsal.os.environ['LP_SUPABASE_DB_URL'] = 'postgresql://lp-read'
        rehearsal.os.environ['SUPABASE_DB_URL'] = 'postgresql://write-account'
        FakeConnection.tables_it_can_change = 0
        FakeConnection.identity = ('run-1', 1, 'a' * 64)
        self.expected = {'run_id': 'run-1', 'programs': 1, 'programs_sha256': 'a' * 64}
        self.saved_env['LP_EXPECTED_PUBLICATION_BASELINE'] = rehearsal.os.environ.get('LP_EXPECTED_PUBLICATION_BASELINE')

    def tearDown(self):
        for name, module in self.saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        sys.path[:], sys.argv[:] = self.saved_path, self.saved_argv
        for key, value in self.saved_env.items():
            if value is None:
                rehearsal.os.environ.pop(key, None)
            else:
                rehearsal.os.environ[key] = value
        self.tmp.cleanup()

    def fresh(self, mode=None):
        sys.modules.pop('publish_lp_programs', None)
        sys.path[:] = self.saved_path
        import importlib
        importlib.invalidate_caches()
        if mode is not None:
            original = rehearsal.importlib.import_module

            def load(name):
                module = original(name)
                module.MODE.clear()
                module.MODE.update(mode)
                return module
            rehearsal.importlib.import_module = load
            self.addCleanup(setattr, rehearsal.importlib, 'import_module', original)

    def take(self, now=None):
        from datetime import datetime, timezone
        return rehearsal.take_baseline(self.root / 'code', self.root / 'base', self.expected,
                                       now or datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc))

    def run_it(self, mode=None, label='main'):
        if not (self.root / 'base' / rehearsal.CARD).exists():
            self.take()
        self.fresh(mode)
        return rehearsal.rehearse(self.root / 'code', self.root / 'inputs', label, self.root / 'base')

    def test_stops_before_the_save_and_every_transaction_is_read_only(self):
        summary = self.run_it()
        publisher = sys.modules['publish_lp_programs']
        self.assertEqual(publisher.SAVED, [])
        run = self.log[self.log.index(rehearsal.ACCOUNT_SQL) - 1:]
        self.assertEqual(run[:3], ['SET TRANSACTION READ ONLY', rehearsal.ACCOUNT_SQL, 'SHOW default_transaction_read_only'])
        self.assertEqual(run[3], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        self.assertEqual(summary['db_account'], {'superuser': False, 'bypass_rls': False, 'tables_it_can_change': 0,
                                                 'default_read_only': 'off', 'can_write': False})
        self.assertEqual(rehearsal.os.environ['SUPABASE_DB_URL'], 'postgresql://lp-read')
        self.assertFalse(any(s.lstrip().upper().startswith('INSERT') for s in self.log))
        self.assertEqual(summary['programs'], 2)
        self.assertEqual(summary['against_stored']['added'], ['new-2027'])
        self.assertEqual(summary['against_stored']['changed_fields'], {'kdb-2026': ['amount', 'checked_at']})
        self.assertEqual(summary['kept_previous'], [{'program_id': 'kdb-2026', 'field': 'deadline', 'since': '2026-12-29'}])
        self.assertEqual(summary['baseline']['run_id'], 'run-1')
        self.assertEqual(summary['program_fields']['kdb-2026']['checked_at'], rehearsal._sha('2026-12-31T03:00:00+00:00'))
        self.assertEqual(summary['holds'], [{'list': 'institution_collection_holds', 'stage': 'institution_unread',
                                             'institution_id': 'ktcu', 'count': 1}])
        written = json.dumps(summary, ensure_ascii=False)
        for content in (NOTICE_TEXT, '1,000억원', 'SECRET-VALUE', '<p>', 'KDB', '2026-12-01'):
            self.assertNotIn(content, written)

    def test_a_write_or_a_read_write_transaction_is_refused(self):
        for extra in (lambda c: c.execute('UPDATE lp_program_private.program_state SET run_id=1'),
                      lambda c: c.execute("SELECT 1; DELETE FROM lp_program_private.documents"),
                      lambda c: c.execute('SET TRANSACTION READ WRITE'),
                      lambda c: c.execute('SET LOCAL transaction_read_only = off'),
                      lambda c: c.execute("SELECT set_config('transaction_read_only','off',true)"),
                      lambda c: c.execute('SELECT pg_advisory_lock(1)'),
                      lambda c: c.cursor()):
            with self.subTest(), self.assertRaises(rehearsal.RehearsalRefused):
                self.run_it({'extra': extra})

    def test_without_the_lp_address_it_stops_and_never_uses_the_write_account(self):
        rehearsal.os.environ.pop('LP_SUPABASE_DB_URL')
        with self.assertRaisesRegex(rehearsal.RehearsalRefused, 'LP_SUPABASE_DB_URL'):
            self.take()
        self.assertEqual(self.log, [])
        for environ in ({}, {'SUPABASE_DB_URL': 'postgresql://write-account'}, {'LP_SUPABASE_DB_URL': '  '}):
            with self.subTest(environ=environ), self.assertRaises(rehearsal.RehearsalRefused):
                rehearsal.rehearsal_url(environ)

    def test_an_account_that_could_write_is_named_in_the_summary(self):
        FakeConnection.tables_it_can_change = 3
        summary = self.run_it()
        self.assertTrue(summary['db_account']['can_write'])
        text = rehearsal.markdown(rehearsal.compare(summary, summary), summary, summary)
        self.assertIn('database account: **could write** (tables it may change 3', text)

    def test_a_publisher_that_never_reaches_the_save_is_reported(self):
        path = self.root / 'code/services/lp/src/publish_lp_programs.py'
        self.take()
        path.write_text(FAKE_PUBLISHER.replace("    publish_prepared(report, data, pages, revision, 'multi_lp')\n", ''))
        with self.assertRaisesRegex(rehearsal.RehearsalRefused, 'without reaching the save'):
            self.run_it()

    def test_one_stored_state_is_read_once_and_must_be_the_expected_one(self):
        card = self.take()
        self.assertEqual(card['programs_sha256'], 'a' * 64)
        self.assertEqual(card['clock'], '2026-12-31T03:00:00+00:00')
        for wrong in ({'run_id': 'run-0'}, {'programs': 130}, {'programs_sha256': 'b' * 64}):
            with self.subTest(wrong=wrong):
                self.expected = {**self.expected, **wrong}
                with self.assertRaisesRegex(rehearsal.RehearsalRefused, 'not the expected one: ' + next(iter(wrong))):
                    self.take()
                self.expected = {'run_id': 'run-1', 'programs': 1, 'programs_sha256': 'a' * 64}

    def test_a_save_between_the_export_and_a_side_stops_that_side(self):
        self.take()
        with self.assertRaisesRegex(rehearsal.RehearsalRefused, 'not reused'):
            self.run_it({'run': 'run-2'})

    def test_the_stored_state_is_checked_again_afterwards(self):
        card = self.take()
        self.assertEqual(rehearsal.verify_baseline(card)['run_id'], 'run-1')
        FakeConnection.identity = ('run-2', 1, 'a' * 64)
        with self.assertRaisesRegex(rehearsal.RehearsalRefused, 'changed during'):
            rehearsal.verify_baseline(card)

    def test_it_never_runs_in_a_collection_window(self):
        from datetime import datetime, timezone
        for hour, minute in ((0, 20), (1, 59), (6, 20), (8, 0)):  # 09:20-11:00, 15:20-17:00 KST, Thursday
            with self.subTest(hour=hour), self.assertRaisesRegex(rehearsal.RehearsalRefused, 'collection window'):
                self.take(datetime(2026, 12, 31, hour, minute, tzinfo=timezone.utc))
        self.assertFalse(rehearsal.in_collection_window(datetime(2027, 1, 2, 0, 30, tzinfo=timezone.utc)))  # Saturday
        self.assertFalse(rehearsal.in_collection_window(datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc)))

    def test_both_sides_on_one_clock_differ_only_where_the_code_differs(self):
        a = self.run_it()
        b = self.run_it(label='new')
        diff = rehearsal.compare(a, b)
        self.assertEqual(diff['programs_differ'], [])
        self.assertTrue(diff['verdict']['same_baseline'])

    def test_fields_pages_data_keys_and_kept_facts_are_judged(self):
        a = self.run_it({'kept': [], 'change': lambda ps: ps[0].pop('deadline')})
        b = self.run_it({'kept': [{'program_id': 'kdb-2026', 'group': 'schedule', 'lost': ['deadline'],
                                   'state': 'no_source', 'since': '2026-12-31'}]}, label='new')
        diff = rehearsal.compare(a, b)
        self.assertEqual(diff['program_field_diffs'], {'kdb-2026': ['deadline']})
        self.assertEqual(diff['kept_check'][0]['valid'], True)
        self.assertEqual(diff['data_keys_differ'], ['kept_previous_facts'])
        self.assertTrue(diff['passed'], diff['verdict'])
        # A kept fact that main did not lose is not allowed.
        a2 = self.run_it({'kept': []})
        self.assertFalse(rehearsal.compare(a2, b)['verdict']['every_kept_fact_was_lost_by_main'])
        # A page with no differing program on it stops; so does an unexpected data key.
        c = self.run_it({'kept': [], 'about': 'other text', 'data': {'surprise': 1}}, label='new')
        diff = rehearsal.compare(a2, c)
        self.assertEqual(diff['pages_unrelated'], ['lp/about.html'])
        self.assertEqual(diff['data_keys_unexpected'], ['surprise'])
        self.assertFalse(diff['verdict']['no_unrelated_page'])
        self.assertFalse(diff['verdict']['no_unexpected_data_key'])
        self.assertFalse(diff['passed'])
        written = json.dumps(diff, ensure_ascii=False)
        for content in ('other text', '2026-12-01', 'SECRET-VALUE'):
            self.assertNotIn(content, written)

    def test_a_kept_result_event_is_allowed_only_when_main_lost_a_stored_one_and_added_nothing_the_branch_lacks(self):
        old = {'type': '선정 결과', 'date': '2026-08-20', 'url': 'https://x/1'}
        new = {'type': '선정 결과', 'date': '2026-12-30', 'url': 'https://x/2'}
        stored = {'programs': [{'id': 'p', 'events': [old]}]}
        kept = [{'program_id': 'p', 'group': 'outcome', 'lost': ['result_events'], 'state': 'no_source', 'since': 'd'}]
        cases = (([], [old], True),            # main lost the stored result: keeping it is right
                 ([old, new], [old], False),   # main added a newer result; the branch blocks the news
                 ([new], [old], False),        # main replaced the result; keeping only the old hides the change
                 ([new], [old, new], True))    # the branch keeps the old result and has the new one too
        for events, branch_events, valid in cases:
            with self.subTest(main=len(events), branch=len(branch_events)):
                branch = rehearsal.summarize({'programs': [{'id': 'p', 'events': branch_events}], 'kept_previous_facts': kept},
                                             {}, {'notices': []}, stored, 'new')
                main = rehearsal.summarize({'programs': [{'id': 'p', 'events': events}]}, {}, {'notices': []}, stored, 'main')
                check = rehearsal.compare(main, branch)['kept_check'][0]
                self.assertEqual(check['valid'], valid)
                self.assertEqual(rehearsal.compare(main, branch)['verdict']['every_kept_fact_was_lost_by_main'], valid)

    def test_an_event_neither_stored_nor_in_main_stops_unless_written_down_exactly(self):
        old = {'type': '모집 공고', 'date': '2026-07-01', 'url': 'https://x/0'}
        made = {'type': '선정 결과', 'date': '2026-08-20', 'title': '선정 결과', 'url': 'https://x/9'}
        stored = {'programs': [{'id': 'p', 'events': [old]}, {'id': 'q', 'events': [old]}]}
        main = rehearsal.summarize(stored, {}, {'notices': []}, stored, 'main')
        def branch(p_events, q_events=(old,)):
            return rehearsal.summarize({'programs': [{'id': 'p', 'events': p_events}, {'id': 'q', 'events': list(q_events)}]},
                                       {}, {'notices': []}, stored, 'new')
        expected = {'p': {rehearsal._sha(made)}}
        cases = ((branch([old]), None, True),                                   # nothing added
                 (branch([old, made]), None, False),                            # an event nobody had: stop
                 (branch([old, made]), expected, True),                         # exactly the expected event
                 (branch([old, dict(made, date='2026-08-21')]), expected, False),  # not letter for letter
                 (branch([old]), expected, False),                              # the expected event is missing
                 (branch([old, made], [old, made]), expected, False))           # the same event on another program
        for i, (b, exp, ok) in enumerate(cases):
            with self.subTest(case=i):
                diff = rehearsal.compare(main, b, exp)
                self.assertEqual(diff['verdict']['no_invented_event'], ok, diff['invented_events_refused'])
                self.assertNotIn('2026-08-2', json.dumps(diff, ensure_ascii=False))

    def test_a_kept_result_with_an_event_nobody_had_is_not_valid(self):
        old = {'type': '선정 결과', 'date': '2026-08-20', 'url': 'https://x/1'}
        made = {'type': '선정 결과', 'date': '2026-12-01', 'url': 'https://x/3'}
        stored = {'programs': [{'id': 'p', 'events': [old]}]}
        kept = [{'program_id': 'p', 'group': 'outcome', 'lost': ['result_events'], 'state': 'no_source', 'since': 'd'}]
        main = rehearsal.summarize({'programs': [{'id': 'p', 'events': []}]}, {}, {'notices': []}, stored, 'main')
        branch = rehearsal.summarize({'programs': [{'id': 'p', 'events': [old, made]}], 'kept_previous_facts': kept},
                                     {}, {'notices': []}, stored, 'new')
        self.assertFalse(rehearsal.compare(main, branch)['kept_check'][0]['valid'])

    def test_the_expected_events_file_is_read_and_the_workflow_passes_it(self):
        path = ROOT / 'services/lp/tools/rehearsal_expected_events.json'
        events = rehearsal.load_expected_events(path)
        self.assertEqual(list(events), ['kdb-2026-a3119e57d7265946'])
        self.assertIn('--expected-events tool/services/lp/tools/rehearsal_expected_events.json',
                      (ROOT / '.github/workflows/rehearse-lp-publication.yml').read_text())
        review = ROOT / 'data/lp_program_official_result_reviews.json'
        if review.exists():  # on the branch that carries the reviewed result: the same event, letter for letter
            row = json.loads(review.read_text())['official_result_reviews'][0]
            self.assertEqual(events[row['program_id']], {rehearsal._sha({'type': '선정 결과', 'date': row['announced_date'],
                                                                        'title': '선정 결과', 'url': row['result_url']})})
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'e.json'
            bad.write_text(json.dumps({'kind': 'other', 'events': {}}))
            with self.assertRaises(rehearsal.RehearsalRefused):
                rehearsal.load_expected_events(bad)

    def _context_pair(self, branch_change):
        """main and branch summaries over two programs; branch_change edits the branch's notice context."""
        def data(scope_p, scope_q):
            return {'programs': [{'id': 'p', 'asset_scope': scope_p}, {'id': 'q', 'asset_scope': scope_q}],
                    'public_notice_context': {
                        'schemaVersion': 'v1', 'reportDate': 'd',
                        'notices': [{'noticeId': 'p', 'assetClass': 'PE'}, {'noticeId': 'q', 'assetClass': 'PE'}],
                        'programs': [{'id': 'p', 'assetScope': 'PE'}, {'id': 'q', 'assetScope': 'PE'}],
                        'institutions': [{'lpCode': 'x', 'lpName': 'X'}],
                        'fundCommitments': [{'programId': 'q', 'amountKrw': 1}]}}
        main = data('PE', 'PE')
        branch = data('PE·VC 공동 모집', 'PE')
        branch_change(branch['public_notice_context'])
        return (rehearsal.summarize(main, {}, {'notices': []}, label='main'),
                rehearsal.summarize(branch, {}, {'notices': []}, label='new'))

    def test_notice_context_may_differ_only_in_rows_of_written_down_programs(self):
        def only_p(c):
            c['notices'][0]['assetClass'] = 'PE·VC'
            c['programs'][0]['assetScope'] = 'PE·VC'
        main, branch = self._context_pair(only_p)
        diff = rehearsal.compare(main, branch, None, {'p'})
        self.assertTrue(diff['verdict']['no_unexpected_data_key'], diff['notice_context_rows_unexpected'])
        self.assertEqual(sorted(diff['notice_context_rows_differ']), ['notices#0', 'programs#0'])
        self.assertNotIn('PE·VC', json.dumps(diff, ensure_ascii=False))  # names and ids only, no values
        # Not written down, or written down but the program itself does not differ: stop.
        self.assertFalse(rehearsal.compare(main, branch)['verdict']['no_unexpected_data_key'])
        self.assertFalse(rehearsal.compare(main, branch, None, {'q'})['verdict']['no_unexpected_data_key'])

    def test_any_other_row_of_the_notice_context_stops(self):
        def also(change):
            def edit(c):
                c['programs'][0]['assetScope'] = 'PE·VC'
                change(c)
            return edit
        others = {
            'a row of another program': lambda c: c['notices'][1].update(assetClass='VC'),
            'a fund commitment of another program': lambda c: c['fundCommitments'][0].update(amountKrw=2),
            'an institution row': lambda c: c['institutions'][0].update(lpName='Y'),
            'a value outside the lists': lambda c: c.update(reportDate='e'),
            'a row added': lambda c: c['notices'].append({'noticeId': 'p', 'assetClass': 'PE'}),
            'a row removed': lambda c: c['notices'].pop(0),
        }
        for name, change in others.items():
            with self.subTest(name):
                main, branch = self._context_pair(also(change))
                diff = rehearsal.compare(main, branch, None, {'p'})
                self.assertFalse(diff['verdict']['no_unexpected_data_key'])
                self.assertFalse(diff['passed'])
                self.assertIn('public_notice_context', diff['data_keys_unexpected'])
        # Another data key never passes, whatever is written down.
        main, branch = self._context_pair(lambda c: None)
        main['data_key_sha256']['other'], branch['data_key_sha256']['other'] = 'a', 'b'
        self.assertEqual(rehearsal.compare(main, branch, None, {'p'})['data_keys_unexpected'], ['other'])

    def test_the_written_down_programs_are_read_from_the_expected_events_file(self):
        path = ROOT / 'services/lp/tools/rehearsal_expected_events.json'
        self.assertEqual(rehearsal.load_context_programs(path), {
            'ibk-2025-18fd0388efb1dbc2', 'ibk-2026-bc3a60706f5f1e6a', 'kdb-2026-a5ceeffdc12a3ed1'})
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'e.json'
            for content in ({'kind': 'other'}, {'kind': rehearsal.EXPECTED_EVENTS_KIND, 'events': {}, 'notice_context_programs': 'p'},
                            {'kind': rehearsal.EXPECTED_EVENTS_KIND, 'events': {}, 'notice_context_programs': ['']}):
                bad.write_text(json.dumps(content))
                with self.subTest(content=content), self.assertRaises(rehearsal.RehearsalRefused):
                    rehearsal.load_context_programs(bad)
            bad.write_text(json.dumps({'kind': rehearsal.EXPECTED_EVENTS_KIND, 'events': {}}))
            self.assertEqual(rehearsal.load_context_programs(bad), set())

    def test_checked_at_only_is_counted_apart(self):
        a = rehearsal.summarize({'programs': [{'id': 'x', 'checked_at': '1'}]}, {}, {'notices': []}, label='main')
        b = rehearsal.summarize({'programs': [{'id': 'x', 'checked_at': '2'}]}, {}, {'notices': []}, label='new')
        diff = rehearsal.compare(a, b)
        self.assertEqual((diff['checked_at_only'], diff['program_field_diffs']), (['x'], {}))

    def test_an_error_prints_only_its_kind(self):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            code = rehearsal.main(['compare', str(self.root / 'missing-a.json'), str(self.root / 'missing-b.json'),
                                   '--output', str(self.root / 'd.json')])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue().strip(), '::error::rehearsal failed: FileNotFoundError')

    def test_compare_names_what_differs_without_content(self):
        a = rehearsal.summarize({'programs': [{'id': 'x', 'v': 1}, {'id': 'y'}]}, {'p': 'a'}, {'notices': []}, label='main')
        b = rehearsal.summarize({'programs': [{'id': 'x', 'v': 2}, {'id': 'z'}]}, {'p': 'b'}, {'notices': []}, label='new')
        diff = rehearsal.compare(a, b)
        self.assertEqual((diff['only_in_a'], diff['only_in_b'], diff['programs_differ'], diff['pages_differ']),
                         (['y'], ['z'], ['x', 'y', 'z'], ['p']))
        self.assertIn('programs that differ: 3', rehearsal.markdown(diff, a, b))


class RealPublisherShape(unittest.TestCase):
    def test_the_publisher_still_saves_only_through_publish_prepared_after_prepare(self):
        source = (ROOT / 'services/lp/src/publish_lp_programs.py').read_text()
        body = source[source.index('def main():'):]
        self.assertLess(body.index('= prepare_publication(report'), body.rindex('publish_prepared(report, data, pages'))
        self.assertIn('data, pages = prepare(current, report', source)


class RealPublisherHasWhatTheRehearsalUses(unittest.TestCase):
    def test_the_names_the_rehearsal_calls_or_replaces_exist(self):
        source = (ROOT / 'services/lp/src/publish_lp_programs.py').read_text()
        self.assertIn('from datetime import datetime, timezone', source)
        for name in ('connect', 'baseline', 'publication_revision', 'baseline_publication', 'read_exported_baseline',
                     'prepare', 'prepare_publication', 'publish_prepared', 'main'):
            with self.subTest(name=name):
                self.assertRegex(source, rf'(?m)^def {name}\(')
        self.assertIn("'--reuse-baseline'", source)
        self.assertIn("os.environ.get('LP_EXPECTED_PUBLICATION_BASELINE')", source)
        self.assertIn('current = read_exported_baseline(*exported_baseline, revision) if exported_baseline else None', source)


class WriteFunctions(unittest.TestCase):
    def test_every_writing_function_of_the_real_publisher_fails_in_a_rehearsal(self):
        sys.path.insert(0, str(ROOT / 'services/lp/src'))
        import importlib
        publisher = importlib.import_module('publish_lp_programs')
        # main's publisher has no state copy yet (check_state_copy); the tool skips names a tree lacks.
        present = [name for name in rehearsal.WRITE_FUNCTIONS if hasattr(publisher, name)]
        self.assertLessEqual({'publish_prepared', 'store_documents', 'store_public_state'}, set(present))
        saved = {name: getattr(publisher, name) for name in present}
        try:
            rehearsal.block_writes(publisher)
            for name in present:
                with self.subTest(name), self.assertRaisesRegex(rehearsal.RehearsalRefused, name):
                    getattr(publisher, name)(None, None, None, None, None)
        finally:
            for name, function in saved.items():
                setattr(publisher, name, function)

    def test_the_list_names_every_function_that_writes_or_uploads(self):
        source = (ROOT / 'services/lp/src/publish_lp_programs.py').read_text()
        import re
        writers = set()
        for match in re.finditer(r'^def (\w+)\(', source, re.M):
            body = source[match.end():].split('\ndef ', 1)[0]
            if re.search(r'INSERT INTO|UPDATE lp_|DELETE FROM|\.upload\(|release_store', body):
                writers.add(match.group(1))
        self.assertLessEqual(writers, set(rehearsal.WRITE_FUNCTIONS) | {'main', 'publish_prepared'}, writers)


class Statements(unittest.TestCase):
    REFUSED = (
        'SET LOCAL transaction_read_only = off',
        "SET LOCAL transaction_read_only TO 'off'",
        'SET LOCAL default_transaction_read_only = off',
        "SET LOCAL role = 'postgres'",
        'SET LOCAL search_path = public',
        'SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE',
        'SET TRANSACTION READ WRITE',
        'SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ WRITE',
        'SET TRANSACTION SNAPSHOT \'0001\'',
        "SELECT set_config('transaction_read_only','off',true)",
        "SELECT pg_catalog.set_config('transaction_read_only','off',true)",
        'SELECT "set_config"(\'transaction_read_only\',\'off\',true)',
        "SELECT SET_CONFIG ('transaction_read_only','off',true)",
        'SELECT pg_advisory_lock(1)',
        'SELECT pg_advisory_xact_lock(1)',
        'SELECT pg_terminate_backend(42)',
        'SELECT some_function()',
        'SELECT public.lp_write_state()',
        'SELECT data INTO TEMP copy FROM lp_program_private.program_state',
        'SELECT 1; SET LOCAL transaction_read_only = off',
        'SELECT 1 /* a */ /* b',
        'SELECT $$x$$',
        'SHOW transaction_read_only; SELECT 1',
    )
    ALLOWED = (
        'SELECT 1',
        "SET LOCAL statement_timeout='120s'",
        "SET LOCAL lock_timeout = '3s'",
        'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY',
        'SHOW transaction_read_only',
        "SELECT set_config_note FROM t WHERE note = 'set_config(1)'",
        'SELECT n FROM s, unnest(%s::text[], %s::text[]) AS m(n, marker)',
        'SELECT count(*), md5(COALESCE(jsonb_agg(to_jsonb(d) ORDER BY id)::text, \'\')) FROM d -- set_config(x)',
        rehearsal.ACCOUNT_SQL,
        rehearsal.IDENTITY_SQL,
    )

    def test_refused(self):
        for sql in self.REFUSED:
            with self.subTest(sql=sql), self.assertRaises(rehearsal.RehearsalRefused):
                rehearsal.check_statement(sql)

    def test_allowed(self):
        for sql in self.ALLOWED:
            with self.subTest(sql=sql):
                rehearsal.check_statement(sql)

    def test_every_read_the_lp_code_sends_is_allowed(self):
        """Reads in services/lp and services/shared pass; only the write paths' locks are refused."""
        import ast
        seen = 0
        for path in sorted([*(ROOT / 'services/lp').rglob('*.py'), *(ROOT / 'services/shared').rglob('*.py')]):
            if '/tests/' in str(path) or path.name == 'rehearse_lp_publication.py':
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if not (isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'execute' and node.args):
                    continue
                arg = node.args[0]
                if isinstance(arg, ast.JoinedStr):
                    sql = ''.join(v.value if isinstance(v, ast.Constant) else 'lp_program_private.program_state'
                                  for v in arg.values)
                elif isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    sql = arg.value
                else:
                    continue
                if not rehearsal._ALLOWED.match(rehearsal._strip_literals(sql)) or 'pg_advisory_xact_lock' in sql \
                        or 'READ WRITE' in sql or rehearsal._WRITE_WORDS.search(rehearsal._strip_literals(sql)):
                    continue
                seen += 1
                with self.subTest(file=path.name, line=node.lineno):
                    rehearsal.check_statement(sql)
        self.assertGreater(seen, 40)


class Workflow(unittest.TestCase):
    def test_manual_read_only_and_kept_for_one_day(self):
        text = (ROOT / '.github/workflows/rehearse-lp-publication.yml').read_text()
        head = text.split('\njobs:\n')[0]
        self.assertIn('workflow_dispatch:', head)
        self.assertNotIn('schedule', head)
        self.assertIn('permissions:\n  contents: read\n  actions: read\n', head)
        self.assertNotIn('lp-program-collection', head)
        for secret in ('SERVICE_ROLE', 'RELEASE_TOKEN', 'SUPABASE_URL:', 'actions/cache/save', 'LP_STATE_SNAPSHOT'):
            self.assertNotIn(secret, text)
        self.assertIn('actions/cache/restore', text)
        self.assertIn('retention-days: 1', text)
        self.assertEqual(text.count('rehearse_lp_publication.py run'), 2)
        self.assertEqual(text.count('rehearse_lp_publication.py baseline'), 2)
        self.assertIn('--verify-only', text)
        for name in ('expected_run_id:', 'expected_programs:', 'expected_programs_sha256:', 'artifact_expires_at',
                     'select(.status != "completed")', '--reuse' if False else '--baseline-dir'):
            self.assertIn(name, text)
        self.assertNotIn('secrets.SUPABASE_DB_URL', text)
        self.assertEqual(text.count('LP_SUPABASE_DB_URL: ${{ secrets.LP_SUPABASE_DB_URL }}'), 4)


class NothingScheduledUsesIt(unittest.TestCase):
    def test_only_the_manual_rehearsal_runs_the_tool_and_no_lp_code_imports_it(self):
        users = [p.name for p in (ROOT / '.github/workflows').glob('*.yml')
                 if 'rehearse_lp_publication' in p.read_text()]
        self.assertEqual(users, ['rehearse-lp-publication.yml'])
        for path in [*(ROOT / 'services').rglob('*.py'), *(ROOT / 'scripts').rglob('*.py')]:
            if '/tests/' in str(path) or path.name == 'rehearse_lp_publication.py':
                continue
            with self.subTest(path=path.name):
                self.assertNotIn('rehearse_lp_publication', path.read_text(errors='replace'))


if __name__ == '__main__':
    unittest.main()
