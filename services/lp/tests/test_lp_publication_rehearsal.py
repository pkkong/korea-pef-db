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
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.log.append(sql)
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

    def tearDown(self):
        for name, module in self.saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        sys.path[:], sys.argv[:] = self.saved_path, self.saved_argv
        self.tmp.cleanup()

    def run_it(self):
        return rehearsal.rehearse(self.root / 'code', self.root / 'inputs', 'main')

    def test_stops_before_the_save_and_every_transaction_is_read_only(self):
        summary = self.run_it()
        publisher = sys.modules['publish_lp_programs']
        self.assertEqual(publisher.SAVED, [])
        self.assertEqual(self.log[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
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


if __name__ == '__main__':
    unittest.main()
