import json
import re
import unittest
from pathlib import Path

from services.lp.src.verify_lp_publication import ScreenMismatch, VERCEL_URL, page_checks, verify

ROOT = Path(__file__).resolve().parents[3]
PUBLICATION = {'run_id': 'run-new', 'program_ids': ['a', 'b'], 'program_aliases': {'old-a': 'a'},
               'program_withdrawals': ['gone'], 'institution_validation_errors': 0}
PAGES = {'a': '진행 일정', 'b': '진행 일정', 'old-a': '<a href="program-a.html">', 'gone': 'data-program-withdrawn="gone"'}


class Site:
    """A fake public host: the Vercel app (headers) or a static site (health.json)."""

    def __init__(self, base, run_id='run-new', headers=True, pages=PAGES, failures=0):
        self.base, self.run_id, self.headers, self.pages, self.failures = base, run_id, headers, pages, failures
        self.asked = []

    def get(self, url):
        self.asked.append(url)
        if self.failures:
            self.failures -= 1
            raise OSError('temporary')
        assert url.startswith(self.base + '/'), url
        path = url[len(self.base) + 1:]
        if path == 'health.json':
            return {}, json.dumps({'status': 'ok', 'run_id': self.run_id})
        program = re.fullmatch(r'program-(.+)\.html', path).group(1)
        headers = {'x-lp-data-source': 'supabase', 'x-lp-run': self.run_id} if self.headers else {}
        return headers, self.pages[program]


def run(site, static_url=''):
    return verify(PUBLICATION, {'a', 'old-a'}, static_url, get=site.get, sleep=lambda _s: None)


class VerifyPublication(unittest.TestCase):
    def test_without_static_address_vercel_headers_are_checked_as_before(self):
        site = Site(VERCEL_URL)
        self.assertEqual(run(site), {'host': 'vercel', 'url': VERCEL_URL, 'run_id': 'run-new', 'pages': 4})
        self.assertNotIn(f'{VERCEL_URL}/health.json', site.asked)
        with self.assertRaises(ScreenMismatch):
            run(Site(VERCEL_URL, run_id='run-old'))
        with self.assertRaises(ScreenMismatch):  # plain files carry no run header
            run(Site(VERCEL_URL, headers=False))

    def test_static_address_reads_run_from_health_and_pages_by_content(self):
        site = Site('https://kpef-lp.pages.dev', headers=False)
        result = run(site, 'https://kpef-lp.pages.dev/')
        self.assertEqual((result['host'], result['pages']), ('static', 4))
        self.assertEqual(site.asked[0], 'https://kpef-lp.pages.dev/health.json')
        self.assertFalse(any('vercel' in url for url in site.asked))

    def test_static_site_still_showing_an_older_run_fails_before_pages(self):
        site = Site('https://kpef-lp.pages.dev', run_id='run-old', headers=False)
        with self.assertRaisesRegex(ScreenMismatch, 'still shows run run-old; this run is run-new'):
            run(site, 'https://kpef-lp.pages.dev')
        self.assertEqual(set(site.asked), {'https://kpef-lp.pages.dev/health.json'})

    def test_missing_alias_or_withdrawal_text_fails_on_either_host(self):
        broken = {**PAGES, 'gone': '<p>다른 화면</p>'}
        for base, static in ((VERCEL_URL, ''), ('https://lp.example', 'https://lp.example')):
            with self.assertRaisesRegex(ScreenMismatch, 'program-gone.html'):
                run(Site(base, pages=broken), static)

    def test_retention_and_temporary_errors(self):
        with self.assertRaisesRegex(AssertionError, 'retained'):
            page_checks(PUBLICATION, {'a', 'lost'})
        site = Site('https://lp.example', headers=False, failures=2)
        self.assertEqual(run(site, 'https://lp.example')['pages'], 4)


class CommandLine(unittest.TestCase):
    """The two calls the workflow makes: the data check, then the screen check from its file."""

    def run_main(self, *args, pages=None, run_id='run-new'):
        import io, sys
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from services.lp.src import verify_lp_publication as tool
        site = Site('https://lp.example', run_id=run_id, headers=False)
        out = io.StringIO()
        with patch.object(sys, 'argv', ['verify', *args]), patch.object(tool, 'fetch', site.get), \
                patch.object(tool.time, 'sleep', lambda _s: None), redirect_stdout(out):
            try:
                tool.main()
                code = 0
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue()

    def files(self, folder, publication=PUBLICATION, baseline=('a', 'old-a')):
        (folder / 'p.json').write_text(json.dumps(publication))
        (folder / 'b.json').write_text(json.dumps({'programs': [{'id': i} for i in baseline]}))
        return str(folder / 'p.json'), str(folder / 'b.json'), str(folder / 'c.json')

    def test_data_check_writes_only_the_public_part_and_screen_check_reads_it(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pub, base, check = self.files(Path(tmp))
            code, out = self.run_main('--publication', pub, '--baseline', base, '--write-check', check)
            self.assertEqual(code, 0, out)
            stored = json.loads(Path(check).read_text())
            self.assertEqual(set(stored), {'run_id', 'program_ids', 'programs_sha256', 'program_aliases',
                                           'program_withdrawals', 'baseline_ids'})
            code, out = self.run_main('--check', check, '--static-url', 'https://lp.example')
            self.assertEqual(code, 0, out)

    def test_bad_publication_stops_before_upload_as_a_data_problem(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pub, base, check = self.files(Path(tmp), baseline=('a', 'lost'))
            code, out = self.run_main('--publication', pub, '--baseline', base, '--write-check', check)
            self.assertEqual(code, 1)
            self.assertIn('title=LP publication incomplete', out)
            self.assertFalse(Path(check).exists())
            pub, base, check = self.files(Path(tmp), {**PUBLICATION, 'institution_validation_errors': 2})
            code, out = self.run_main('--publication', pub, '--baseline', base, '--write-check', check)
            self.assertIn('receipt validation failed', out)

    def test_failed_upload_leaves_the_old_run_and_is_named_a_screen_failure(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pub, base, check = self.files(Path(tmp))
            self.run_main('--publication', pub, '--baseline', base, '--write-check', check)
            code, out = self.run_main('--check', check, '--static-url', 'https://lp.example',
                                      '--upload-result', 'failure', run_id='run-old')
        self.assertEqual(code, 1)
        self.assertIn('title=LP published, screen check failed', out)
        self.assertIn('Upload job: failure.', out)
        self.assertIn('still shows run run-old; this run is run-new', out)


class CollectionWorkflow(unittest.TestCase):
    AUTO = "vars.STATIC_LP_AUTO_DEPLOY == 'true' && github.ref == 'refs/heads/main'"

    def setUp(self):
        self.text = (ROOT / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        self.deploy = (ROOT / '.github/workflows/deploy-static-site.yml').read_text()

    def step(self, name, text=None):
        text = text or self.text
        start = text.index(f'      - name: {name}\n')
        end = text.find('\n      - name: ', start + 1)
        return text[start:end]

    def job(self, name):
        start = self.text.index(f'\n  {name}:\n')
        end = re.search(r'\n  [a-z-]+:\n', self.text[start + 1:])
        return self.text[start:start + 1 + end.start()] if end else self.text[start:]

    def test_without_the_variable_the_collect_job_checks_the_screen_as_before(self):
        verify = self.step('Verify published page', self.job('collect'))
        self.assertIn('id: lp_publication_verify', verify)
        self.assertIn('if: ${{ !(' + self.AUTO + ') }}', verify)
        self.assertIn('--stored', verify)
        self.assertNotIn('kpef-lp.vercel.app', verify)
        collect = self.job('collect')
        self.assertLess(collect.index('Store evidence and publish verified pages'), collect.index('Check the stored publication'))
        self.assertLess(collect.index('Check the stored publication'), collect.index('Verify published page'))
        self.assertIn("steps.lp_publication_verify.outcome == 'success'", self.step('Record institution counts and separate publication from collection health'))
        for job in ('deploy-static-lp', 'verify-static-lp'):
            self.assertIn(self.AUTO, self.job(job))
        # No second upload path inside the collect job.
        self.assertNotIn('wrangler', self.text)
        self.assertNotIn('export_static_site', self.text)

    def test_upload_uses_the_one_deploy_workflow_only_after_a_complete_publication(self):
        self.assertIn("published: ${{ steps.lp_publication_data.outcome == 'success' }}", self.job('collect'))
        deploy = self.job('deploy-static-lp')
        self.assertIn('uses: ./.github/workflows/deploy-static-site.yml', deploy)
        self.assertIn('service: lp', deploy)
        self.assertIn("needs.collect.outputs.published == 'true'", deploy)
        self.assertIn('!cancelled()', deploy)  # a source outage after publication must not block it
        secrets = re.findall(r'^      ([A-Z_]+): \$\{\{ secrets\.', deploy, re.M)
        self.assertEqual(set(secrets), {'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID', 'LP_SUPABASE_DB_URL', 'SUPABASE_DB_URL'})
        self.assertIn('workflow_call:', self.deploy)

    def test_upload_overlapping_a_manual_one_waits_in_the_same_queue(self):
        self.assertIn('group: static-site-${{ inputs.service }}\n  cancel-in-progress: false', self.deploy)
        # The caller adds no queue of its own, so the two can never wait on each other.
        self.assertNotIn('static-site-', self.text)
        self.assertNotIn('concurrency', self.job('deploy-static-lp'))

    def test_screen_check_runs_after_the_upload_even_when_it_failed(self):
        verify = self.job('verify-static-lp')
        self.assertIn('needs: [collect, deploy-static-lp]', verify)
        self.assertIn('!cancelled()', verify)
        self.assertNotIn("needs.deploy-static-lp.result == 'success'", verify)
        self.assertIn('--upload-result "$UPLOAD_RESULT"', verify)
        self.assertIn('build_lp_collection_health.py', verify)
        self.assertIn('lp-screen-check.json', self.step('Keep collection report', self.job('collect')))

    def test_partial_variables(self):
        deploy = self.job('deploy-static-lp')
        # The address is not checked here: the deploy workflow refuses a missing one itself,
        # so a half-set configuration fails loudly instead of being skipped quietly.
        self.assertNotIn('STATIC_LP_URL', deploy)
        self.assertIn('check_addresses', self.step('Check the service and the three new addresses', self.deploy))
        self.assertLess(self.deploy.index('check_addresses'), self.deploy.index('pages deploy'))
        # Without automatic upload the collect job reads the stored state back from the database,
        # never the hand-uploaded or 402 public address.
        verify = self.step('Verify published page', self.job('collect'))
        self.assertIn('--check /tmp/lp-screen-check.json --stored', verify)
        self.assertNotIn('STATIC_LP_URL', verify)

    def test_source_outages_are_reported_even_when_the_screen_check_fails(self):
        outages = self.step('Report official source outages')
        self.assertIn('if: ${{ !cancelled() }}', outages)
        self.assertLess(self.text.index('Verify published page'), self.text.index('Report official source outages'))
        self.assertIn('report_lp_source_outages.py', outages)
        self.assertNotIn('raise SystemExit', outages)
        self.assertIn('/tmp/lp-source-outages.json', self.step('Keep collection report', self.job('collect')))


if __name__ == '__main__':
    unittest.main()
