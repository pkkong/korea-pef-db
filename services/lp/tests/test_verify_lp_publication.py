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


class CollectionWorkflow(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / '.github/workflows/collect-kgrowth-programs.yml').read_text()

    def step(self, name):
        start = self.text.index(f'      - name: {name}\n')
        end = self.text.find('\n      - name: ', start + 1)
        return self.text[start:end]

    def test_upload_waits_for_both_variables_and_runs_before_the_check(self):
        upload = self.step('Upload the new LP files to the static site')
        self.assertIn("if: vars.STATIC_LP_URL != '' && vars.STATIC_LP_AUTO_DEPLOY == 'true'", upload)
        self.assertIn('export_lp_last_good', upload)
        self.assertIn('wrangler@4 pages deploy', upload)
        self.assertLess(self.text.index('Upload the new LP files'), self.text.index('Verify published page'))
        self.assertLess(self.text.index('Store evidence and publish verified pages'), self.text.index('Upload the new LP files'))

    def test_check_uses_the_shared_script_and_keeps_its_outcome_id(self):
        check = self.step('Verify published page')
        self.assertIn('id: lp_publication_verify', check)
        self.assertIn('STATIC_LP_URL: ${{ vars.STATIC_LP_URL }}', check)
        self.assertIn('verify_lp_publication.py', check)
        self.assertIn("institution_validation_errors'] == 0", check)
        self.assertNotIn('kpef-lp.vercel.app', check)
        self.assertIn("steps.lp_publication_verify.outcome == 'success'", self.text)


    def test_source_outages_are_reported_even_when_the_screen_check_fails(self):
        outages = self.step('Report official source outages')
        self.assertIn('if: ${{ !cancelled() }}', outages)
        self.assertLess(self.text.index('Verify published page'), self.text.index('Report official source outages'))


if __name__ == '__main__':
    unittest.main()
