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
    import json, sys
    import psycopg

    SAVED = []

    def connect():
        return psycopg.connect('postgresql://fake')

    def prepare(current, report, **kwargs):
        programs = [dict(p, amount='1,000억원') for p in current['programs']] + [{'id': 'new-2027', 'title': 'NEW'}]
        return {'programs': programs, 'kept_previous_facts': [{'program_id': 'kdb-2026', 'field': 'deadline',
                'since': '2026-12-29', 'value': 'SECRET-VALUE'}],
                'institution_collection_holds': [{'stage': 'institution_unread', 'institution_id': 'ktcu',
                'error': report['notices'][0]['body']}]}, {'lp/index.html': '<p>' + report['notices'][0]['body'] + '</p>'}

    def prepare_publication(report, exported_baseline=None):
        with connect() as conn:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            conn.execute("SET LOCAL statement_timeout='120s'")
            conn.execute('SELECT data FROM lp_program_private.program_state WHERE id=1').fetchone()
            MODE.get('extra', lambda c: None)(conn)
        current = {'programs': [{'id': 'kdb-2026', 'title': 'KDB'}]}
        data, pages = prepare(current, report)
        return data, pages, ('rev', [])

    def publish_prepared(report, data, pages, revision, institution, *a, **k):
        SAVED.append(True)
        with connect() as conn:
            conn.execute('INSERT INTO lp_program_private.program_state VALUES (1)')

    MODE = {}

    def main():
        args = sys.argv[1:]
        report = json.load(open(args[args.index('--collection') + 1]))
        data, pages, revision = prepare_publication(report)
        publish_prepared(report, data, pages, revision, 'multi_lp')
''')


class FakeConnection:
    tables_it_can_change = 0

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

    def run_it(self):
        return rehearsal.rehearse(self.root / 'code', self.root / 'inputs', 'main')

    def test_stops_before_the_save_and_every_transaction_is_read_only(self):
        summary = self.run_it()
        publisher = sys.modules['publish_lp_programs']
        self.assertEqual(publisher.SAVED, [])
        self.assertEqual(self.log[:3], ['SET TRANSACTION READ ONLY', rehearsal.ACCOUNT_SQL, 'SHOW default_transaction_read_only'])
        self.assertEqual(self.log[3], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        self.assertEqual(summary['db_account'], {'superuser': False, 'bypass_rls': False, 'tables_it_can_change': 0,
                                                 'default_read_only': 'off', 'can_write': False})
        self.assertEqual(rehearsal.os.environ['SUPABASE_DB_URL'], 'postgresql://lp-read')
        self.assertFalse(any(s.lstrip().upper().startswith('INSERT') for s in self.log))
        self.assertEqual(summary['programs'], 2)
        self.assertEqual(summary['against_stored']['added'], ['new-2027'])
        self.assertEqual(summary['against_stored']['changed_fields'], {'kdb-2026': ['amount']})
        self.assertEqual(summary['kept_previous'], [{'program_id': 'kdb-2026', 'field': 'deadline', 'since': '2026-12-29'}])
        self.assertEqual(summary['holds'], [{'list': 'institution_collection_holds', 'stage': 'institution_unread',
                                             'institution_id': 'ktcu', 'count': 1}])
        written = json.dumps(summary, ensure_ascii=False)
        for content in (NOTICE_TEXT, '1,000억원', 'SECRET-VALUE', '<p>', 'KDB'):
            self.assertNotIn(content, written)

    def test_a_write_or_a_read_write_transaction_is_refused(self):
        for extra in (lambda c: c.execute('UPDATE lp_program_private.program_state SET run_id=1'),
                      lambda c: c.execute("SELECT 1; DELETE FROM lp_program_private.documents"),
                      lambda c: c.execute('SET TRANSACTION READ WRITE'),
                      lambda c: c.execute('SET LOCAL transaction_read_only = off'),
                      lambda c: c.execute("SELECT set_config('transaction_read_only','off',true)"),
                      lambda c: c.execute('SELECT pg_advisory_lock(1)'),
                      lambda c: c.cursor()):
            with self.subTest():
                sys.modules.pop('publish_lp_programs', None)
                sys.path[:] = self.saved_path
                import importlib
                importlib.invalidate_caches()
                original = rehearsal.importlib.import_module

                def load(name, extra=extra):
                    module = original(name)
                    module.MODE['extra'] = extra
                    return module

                rehearsal.importlib.import_module = load
                try:
                    with self.assertRaises(rehearsal.RehearsalRefused):
                        self.run_it()
                finally:
                    rehearsal.importlib.import_module = original

    def test_without_the_lp_address_it_stops_and_never_uses_the_write_account(self):
        rehearsal.os.environ.pop('LP_SUPABASE_DB_URL')
        with self.assertRaisesRegex(rehearsal.RehearsalRefused, 'LP_SUPABASE_DB_URL'):
            self.run_it()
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
        path.write_text(FAKE_PUBLISHER.replace("    publish_prepared(report, data, pages, revision, 'multi_lp')\n", ''))
        with self.assertRaisesRegex(rehearsal.RehearsalRefused, 'without reaching the save'):
            self.run_it()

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


class WriteFunctions(unittest.TestCase):
    def test_every_writing_function_of_the_real_publisher_fails_in_a_rehearsal(self):
        sys.path.insert(0, str(ROOT / 'services/lp/src'))
        import importlib
        publisher = importlib.import_module('publish_lp_programs')
        saved = {name: getattr(publisher, name) for name in rehearsal.WRITE_FUNCTIONS}
        try:
            rehearsal.block_writes(publisher)
            for name in rehearsal.WRITE_FUNCTIONS:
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
        self.assertNotIn('secrets.SUPABASE_DB_URL', text)
        self.assertEqual(text.count('LP_SUPABASE_DB_URL: ${{ secrets.LP_SUPABASE_DB_URL }}'), 2)


if __name__ == '__main__':
    unittest.main()
