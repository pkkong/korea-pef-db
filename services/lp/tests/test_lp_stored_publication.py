import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from services.lp.src import lp_stored_publication as stored
from services.lp.src import verify_lp_publication as tool

PROGRAMS = [{'id': 'a', 'deadline': '2027-01-20T17:00:00+09:00', 'commitment_amount_krw': 30_000_000_000,
             'selected_gps': [{'name': '컴퍼니케이파트너스'}]}, {'id': 'b', 'status': '접수 마감'}]
CHECK = {'run_id': 'run-new', 'program_ids': ['a', 'b'], 'program_aliases': {'old-a': 'a'},
         'program_withdrawals': ['gone'], 'baseline_ids': ['a', 'old-a'],
         'programs_sha256': stored.content_fingerprint(PROGRAMS)}
PAGES = {'program-a.html': '<h2>진행 일정</h2>', 'program-b.html': '진행 일정',
         'program-old-a.html': '<meta url=program-a.html>', 'program-gone.html': 'data-program-withdrawn="gone"'}


class FakeConn:
    """Answers the three read-only statements the check sends, from an in-memory state."""

    def __init__(self, run_id='run-new', ids=('a', 'b'), aliases=None, withdrawals=None, pages=None, empty=False,
                 kept=(), programs=None, withdrawal_checks=None):
        self.run_id, self.ids, self.empty, self.kept = run_id, list(ids), empty, list(kept)
        self.withdrawal_checks = withdrawal_checks
        self.programs = PROGRAMS if programs is None else programs
        self.aliases = {'old-a': 'a'} if aliases is None else aliases
        self.withdrawals = {'gone': {}} if withdrawals is None else withdrawals
        self.pages = dict(PAGES if pages is None else pages)
        self.sql = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        self.sql.append(sql)
        result = Result(None)
        if sql.startswith('SET TRANSACTION READ ONLY'):
            return result
        if self.empty:
            return Result([])
        if 'jsonb_array_elements' in sql:
            # jsonb hands the programs back with its own key order; the fingerprint must not care.
            programs = json.loads(json.dumps([dict(sorted(p.items(), reverse=True)) for p in self.programs]))
            return Result([(self.run_id, '2026-12-31 00:00:00+00', self.ids, self.aliases, self.withdrawals,
                            self.kept, programs, self.withdrawal_checks)])
        if 'unnest' in sql:
            names, markers = params
            return Result([(n,) for n, m in sorted(zip(names, markers)) if m not in self.pages.get(n, '')])
        if 'pages->>' in sql:
            return Result([(self.pages.get(params[0]),)])
        raise AssertionError(sql)


class Result:
    def __init__(self, rows):
        self.rows = rows or []

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


def check(conn):
    return tool.stored_verify(dict(CHECK), 'postgresql://unused', connect=lambda _url: conn)


class StoredPublication(unittest.TestCase):
    def test_matching_state_is_confirmed_with_count_and_fingerprint(self):
        conn = FakeConn()
        result = check(conn)
        self.assertEqual(result['programs'], 2)
        self.assertEqual(result['fingerprint'], stored.fingerprint(['b', 'a']))
        self.assertFalse(any(re.search(r'\b(INSERT|UPDATE|DELETE)\b', s.upper()) for s in conn.sql))

    def test_every_difference_is_a_failure(self):
        cases = {
            'stored run is run-old': FakeConn(run_id='run-old'),
            'stored 1 programs, this run published 2': FakeConn(ids=('a',)),
            'stored program ids differ': FakeConn(ids=('a', 'c')),
            'alias addresses differ': FakeConn(aliases={}),
            'withdrawal addresses differ': FakeConn(withdrawals={}),
            'stored pages missing or incomplete': FakeConn(pages={**PAGES, 'program-b.html': 'empty'}),
            # 12/31 review: same ids and pages, but a deadline stored wrong.
            'stored program content differs': FakeConn(programs=[{**PROGRAMS[0], 'deadline': None}, PROGRAMS[1]]),
        }
        for message, conn in cases.items():
            with self.subTest(message), self.assertRaises(stored.StoredMismatch) as caught:
                check(conn)
            self.assertIn(message, str(caught.exception))

    def test_a_receipt_without_the_content_fingerprint_fails(self):
        # 12/31 re-review: a receipt that lost programs_sha256 used to skip the content comparison.
        for receipt in ({k: v for k, v in CHECK.items() if k != 'programs_sha256'}, {**CHECK, 'programs_sha256': None},
                        {**CHECK, 'programs_sha256': ''}):
            with self.subTest(receipt.get('programs_sha256')), self.assertRaises(stored.StoredMismatch) as caught:
                tool.stored_verify(receipt, 'postgresql://unused', connect=lambda _url: FakeConn())
            self.assertIn('no program content fingerprint', str(caught.exception))

    def test_connection_is_read_only_from_the_start(self):
        seen = {}
        fake = type(sys)('psycopg')
        fake.connect = lambda url, **kw: seen.update(kw) or 'conn'
        with patch.dict(sys.modules, {'psycopg': fake}):
            self.assertEqual(stored.connect('postgresql://unused'), 'conn')
        self.assertEqual(seen['options'], '-c default_transaction_read_only=on')

    def test_no_stored_state_fails(self):
        with self.assertRaises(stored.StoredMismatch):
            check(FakeConn(empty=True))

    def test_earlier_program_lost_is_a_data_failure_before_reading(self):
        with self.assertRaises(AssertionError):
            tool.stored_verify({**CHECK, 'baseline_ids': ['a', 'lost']}, 'x', connect=lambda _u: FakeConn())

    def test_command_line_reads_database_not_a_public_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'c.json'
            path.write_text(json.dumps(CHECK))
            for conn, code, text in ((FakeConn(), 0, 'Stored LP state matches this run run-new (2 programs'),
                                     (FakeConn(run_id='run-old'), 1, 'title=LP publication not confirmed in the database')):
                out = io.StringIO()
                with patch.object(sys, 'argv', ['verify', '--check', str(path), '--stored']), \
                        patch.dict('os.environ', {'SUPABASE_DB_URL': 'postgresql://unused'}), \
                        patch.object(stored, 'connect', lambda _url, conn=conn: conn), \
                        patch.object(tool, 'fetch', side_effect=AssertionError('no web request')), \
                        redirect_stdout(out):
                    try:
                        tool.main()
                        got = 0
                    except SystemExit as stop:
                        got = stop.code
                self.assertEqual(got, code, out.getvalue())
                self.assertIn(text, out.getvalue())



class Workflows(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[3] / '.github/workflows'

    def test_history_import_reads_the_stored_state_not_the_public_address(self):
        text = (self.ROOT / 'publish-lp-history-import.yml').read_text()
        self.assertNotIn('kpef-lp.vercel.app', text)
        self.assertNotIn('urllib.request', text)
        self.assertLess(text.index('Install LP source replay and database dependencies'),
                        text.index('Keep the current stored schedule and selection for follow-ups'))
        self.assertLess(text.index('Keep the current stored schedule'), text.index('Publish the exact historical addition'))
        self.assertIn("state['run_id'] == os.environ['LP_EXPECTED_PUBLICATION_BASELINE']", text)
        verify = text[text.index('Verify the public state, detail pages and aliases'):]
        self.assertIn('stored.compare(', verify)

    def test_every_step_that_reads_the_database_address_is_given_it(self):
        # 12/31 QA: the history import's post-save check read SUPABASE_DB_URL without env.
        import re
        missing = []
        for path in sorted(self.ROOT.glob('*.yml')):
            lines = path.read_text().splitlines()
            job_env, step, job, in_job_env = False, [], '', False

            def check(step_lines):
                text = '\n'.join(step_lines)
                uses = re.search(r"environ(?:\.get\(|\[)'SUPABASE_DB_URL'|\$SUPABASE_DB_URL|\$\{SUPABASE_DB_URL", text)
                if uses and not job_env and not re.search(r'^\s+SUPABASE_DB_URL: ', text, re.M):
                    missing.append(f'{path.name}:{job}:{step_lines[0].strip()}')

            for line in lines + ['  end:']:
                if re.match(r'^  [A-Za-z0-9_-]+:\s*$', line):
                    if step:
                        check(step)
                    job, job_env, step, in_job_env = line.strip()[:-1], False, [], False
                    continue
                if re.match(r'^    env:\s*$', line):
                    in_job_env = True
                    continue
                if re.match(r'^    \S', line):
                    in_job_env = False
                if in_job_env and 'SUPABASE_DB_URL:' in line:
                    job_env = True
                if re.match(r'^      - ', line):
                    if step:
                        check(step)
                    step = [line]
                elif step:
                    step.append(line)
        self.assertEqual(missing, [])

    def test_daily_collection_reads_the_stored_state(self):
        text = (self.ROOT / 'collect-kgrowth-programs.yml').read_text()
        self.assertIn('verify_lp_publication.py --check /tmp/lp-screen-check.json --stored', text)

    def test_ubuntu_saves_only_when_the_macos_save_job_never_started(self):
        text = (self.ROOT / 'collect-kgrowth-programs.yml').read_text()
        mac = text[text.index('  collect:\n'):text.index('  collect-fallback:\n')]
        fallback = text[text.index('  collect-fallback:\n'):text.index('  # A plain-file host has no database reader')]
        self.assertIn('runs-on: macos-latest', mac)
        self.assertIn('runs-on: ubuntu-latest', fallback)
        self.assertIn("needs: [collect]", fallback)
        self.assertIn("needs.collect.result == 'cancelled' && needs.collect.outputs.started != 'true'", fallback)
        self.assertIn('started: ${{ steps.started.outputs.started }}', mac)
        # The marker is the macOS job's first step; after it both jobs run the very same steps.
        marker = 'id: started\n        run: echo "started=true" >> "$GITHUB_OUTPUT"\n'
        self.assertLess(mac.index(marker), mac.index('- uses: actions/checkout@v6'))
        # One difference: growth finance declines automated visits, so only the usual job asks its site.
        steps = lambda job: job[job.index('      - uses: actions/checkout@v6'):]
        read = ('        run: python3 services/lp/src/collect_kgrowth_programs.py --baseline /tmp/lp-baseline.json '
                '--lookback-days 365 --listing-pages 20 --output /tmp/kgrowth-collection.json\n')
        search = ('          if [ -f /tmp/lp-shared-collection.json ]; then\n'
                  '            python3 services/lp/src/discover_growth_originals.py --input /tmp/lp-shared-collection.json '
                  '--native-input /tmp/kgrowth-collection.json --output /tmp/lp-shared-collection.json\n          fi\n')
        unread = ('        # This site declines automated visits: only the usual job reads it. Here it is listed as unread\n'
                  '        # and keeps its stored programs.\n'
                  '        run: python3 services/lp/src/collect_kgrowth_programs.py --stand-in --output /tmp/kgrowth-collection.json\n')
        self.assertEqual((steps(mac).count(read), steps(mac).count(search)), (1, 1))
        self.assertEqual(steps(mac).replace(read, unread).replace(search, ''), steps(fallback))


    def test_a_collection_job_without_a_runner_is_run_once_on_another_kind(self):
        import re
        text = (self.ROOT / 'collect-kgrowth-programs.yml').read_text()
        jobs = dict(re.findall(r'^  ([a-z-]+):\n((?:    .*\n|\n|  #.*\n)+)', text[text.index('\njobs:\n'):], re.M))
        save_needs = re.search(r'needs: \[(.+)\]', jobs['collect'])[1].split(', ')
        steps = lambda body: re.sub(r'\n  #.*', '', body[body.index('    steps:\n'):]).rstrip()
        mark = ("      - name: Mark that this job started\n        id: started\n"
                "        run: echo \"started=true\" >> \"$GITHUB_OUTPUT\"\n")
        for name, runner in (('collect-koreapost', 'ubuntu-latest'), ('collect-institution-boards', 'ubuntu-latest')):
            with self.subTest(job=name):
                first, retry = jobs[name], jobs[name + '-retry']
                self.assertTrue(steps(first).startswith('    steps:\n' + mark))
                self.assertEqual(steps(first).replace(mark, ''), steps(retry).replace(f'name: {name}-retry', f'name: {name}').replace(' --stand-in', ''))
                self.assertIn(f'runs-on: {runner}\n', retry)
                self.assertIn(f"if: ${{{{ !cancelled() && needs.{name}.result == 'cancelled' && needs.{name}.outputs.started != 'true' }}}}\n", retry)
                self.assertIn(name, save_needs)
                self.assertIn(name + '-retry', save_needs)      # the save waits for whichever ran
        # sites counted as declining automated visits, or that gave no answer to the 12/31 check
        for name in ('collect-kexim', 'collect-kfinco', 'collect-ktcu'):
            self.assertNotIn(name + '-retry', jobs)
            self.assertIn(name, save_needs)

    def test_the_board_stand_in_skips_refusing_boards_and_has_no_relay(self):
        text = (self.ROOT / 'collect-kgrowth-programs.yml').read_text()
        start = text.index('  collect-institution-boards-retry:\n')
        retry = text[start:text.index('  collect:\n', start)]
        self.assertEqual(retry.count('collect_lp_institution_boards.py --stand-in '), 1)
        self.assertNotIn('LP_SOURCE_WORKER_TOKEN', retry)
        self.assertEqual(text.count('collect_lp_institution_boards.py --stand-in '), 1)     # the usual job reads every board
        self.assertNotIn('collect-shared-retry', text)          # its two associations decline or block

    def test_a_failed_institution_still_reaches_the_save_and_the_unread_list(self):
        import re
        text = (self.ROOT / 'collect-kgrowth-programs.yml').read_text()
        for name in ('collect-ktcu',):
            job = text[text.index(f'\n  {name}:\n'):]
            job = job[:re.search(r'\n  [a-z-]+:\n', job[3:]).start() + 3]
            # only a page outline goes where the one-day upload looks
            self.assertIn('--output /tmp/ktcu-collection.json --failed-outline /tmp/lp-page-outlines/ktcu.html\n', job)
            upload = job[job.index('- name: Pass official evidence to publisher'):job.index('- name: Keep the outline')]
            self.assertIn('        if: always()\n', upload)
            self.assertIn('path: /tmp/ktcu-collection.json\n', upload)
        calls = re.findall(r'report_lp_source_outages\.py (.+)', text)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all('--growth /tmp/kgrowth-collection.json ' in call for call in calls))


if __name__ == '__main__':
    unittest.main()


class Receipt(unittest.TestCase):
    def test_the_save_receipt_carries_the_content_fingerprint_the_read_back_compares(self):
        sys.path.insert(0, str(Path(stored.__file__).parent))
        import publish_lp_programs as publisher
        out = io.StringIO()
        with redirect_stdout(out):
            publisher.print_receipt('run-new', {'notices': []},
                                    {'programs': [{**p, 'institution_id': 'kdb'} for p in PROGRAMS]})
        receipt = json.loads(out.getvalue())
        self.assertEqual(receipt['programs_sha256'],
                         stored.content_fingerprint([{**p, 'institution_id': 'kdb'} for p in PROGRAMS]))
        self.assertEqual(tool.screen_check({'institution_validation_errors': 0, **receipt, 'program_aliases': {},
                                            'program_withdrawals': []}, set())['programs_sha256'],
                         receipt['programs_sha256'])
