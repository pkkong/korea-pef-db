"""Each institution stands alone in a publication.

A failed, missing or empty source keeps its last verified data with its error and time; the verified
changes of the other institutions are saved. An empty result never replaces stored data, and a run in
which no source was read saves nothing.
"""
import copy
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
from publish_lp_programs import prepare, print_receipt

CHECKED = '2026-12-31T02:00:00+00:00'


def rendered(value):
    # The page builder adds page keys to GP rows; that is not a change of stored facts.
    if isinstance(value, dict):
        return {k: rendered(v) for k, v in value.items() if k != 'page_key'}
    if isinstance(value, list):
        return [rendered(v) for v in value]
    return value
PRIORITY = ('ktcu', 'koreapost', 'kexim')


class SourceIsolation(unittest.TestCase):
    def setUp(self):
        environ = patch.dict('os.environ')
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('LP_BRIEF_ARCHIVE_URL', None)
        self.data = json.loads((SRC.parents[2] / 'data/lp_programs_pilot.json').read_text())
        growth = next(p for p in self.data['programs'] if p['institution_id'] == 'kgrowth')
        self.data['tracked_notices'] = [{'source_id': 'stored', 'url': 'https://www.kgrowth.or.kr/notice_view.asp?idx=1'}]
        self.data['kgrowth_offering_terms'] = {'https://www.kgrowth.or.kr/stored': {'stored': True}}
        self.growth_report = {'checked_at': CHECKED, 'programs': [copy.deepcopy(growth)],
                              'notices': [{'source_id': '1047', 'title': '공고', 'date': '2026-09-21', 'body': '본문',
                                           'url': 'https://www.kgrowth.or.kr/notice_view.asp?idx=1047'}]}
        post = next(p for p in self.data['programs'] if p['institution_id'] == 'koreapost')
        ktcu = next(p for p in self.data['programs'] if p['institution_id'] == 'ktcu')
        kexim = {**copy.deepcopy(post), 'id': 'kexim-2026-isolation', 'institution_id': 'kexim',
                 'institution_name': '한국수출입은행'}
        self.data['programs'].append(copy.deepcopy(kexim))
        self.stored = {'ktcu': copy.deepcopy(ktcu), 'koreapost': copy.deepcopy(post), 'kexim': copy.deepcopy(kexim)}
        # This run's verified change for each priority institution: a new title.
        self.changed = {i: {**copy.deepcopy(p), 'title': p['title'] + ' (이번 실행)'} for i, p in self.stored.items()}
        hosts = {'ktcu': 'https://www.ktcu.or.kr/PPW-CSB-000101/1', 'koreapost': 'https://www.kpasset.go.kr/1',
                 'kexim': 'https://www.koreaexim.go.kr/HPHKBI039M01/1'}
        self.notices = {i: [{'source_id': i + '-1', 'url': url, 'date': '2026-12-30', 'title': '공식 공고',
                             'body': '공식 본문'}] for i, url in hosts.items()}
        for name, value in (('project_ktcu', 'ktcu'), ('project_post', 'koreapost'), ('project_kexim', 'kexim')):
            projector = patch('publish_lp_programs.' + name, side_effect=self.projector(value))
            projector.start()
            self.addCleanup(projector.stop)
        for name in ('suggest_ktcu', 'suggest_post', 'suggest_kexim', 'discover_ktcu', 'discover_post', 'discover_kexim'):
            quiet = patch('publish_lp_programs.' + name, return_value=[])
            quiet.start()
            self.addCleanup(quiet.stop)
        self.raising = set()

    def projector(self, institution):
        def project(notices, checked_at):
            if institution in self.raising:
                raise ValueError('official table changed')
            return [copy.deepcopy(self.changed[institution])], []
        return project

    def report(self, growth=None, failed=()):
        report = copy.deepcopy(growth if growth is not None else self.growth_report)
        report['priority_sources'] = {
            i: ({'notices': [], 'programs': [], 'holds': [], 'error': 'ValueError: Missing or duplicate KTCU board container'}
                if i in failed else {'notices': copy.deepcopy(self.notices[i]), 'holds': []}) for i in PRIORITY}
        return report

    def program(self, data, institution):
        return next(p for p in data['programs'] if p['id'] == self.stored[institution]['id'])

    def test_normal_run_saves_every_institution(self):
        data, _ = prepare(self.data, self.report())
        for i in PRIORITY:
            self.assertEqual(self.program(data, i)['title'], self.changed[i]['title'])
        self.assertEqual({i: s['state'] for i, s in data['source_status'].items()},
                         {'kgrowth': 'read', 'ktcu': 'read', 'koreapost': 'read', 'kexim': 'read'})

    def test_each_priority_failure_keeps_only_that_institution(self):
        for failed in PRIORITY:
            with self.subTest(failed=failed):
                data, pages = prepare(self.data, self.report(failed=(failed,)))
                self.assertEqual(self.program(data, failed), self.stored[failed])
                for other in set(PRIORITY) - {failed}:
                    self.assertEqual(self.program(data, other)['title'], self.changed[other]['title'])
                status = data['source_status'][failed]
                self.assertEqual(status['state'], 'kept_previous')
                self.assertIn('KTCU board container', status['error'])
                self.assertEqual(status['checked_at'], CHECKED)
                self.assertEqual(data['source_status']['kgrowth']['state'], 'read')
                self.assertTrue(pages)

    def test_a_projection_error_keeps_only_that_institution(self):
        self.raising = {'ktcu'}
        data, _ = prepare(self.data, self.report())
        self.assertEqual(self.program(data, 'ktcu'), self.stored['ktcu'])
        self.assertEqual(self.program(data, 'kexim')['title'], self.changed['kexim']['title'])
        self.assertIn('official table changed', data['source_status']['ktcu']['error'])

    def test_growth_failure_keeps_stored_growth_and_saves_the_others(self):
        growth = {g['id']: g for g in self.data['programs'] if g['institution_id'] == 'kgrowth'}
        for name, report in (('error', {'checked_at': CHECKED, 'notices': [], 'error': 'growth listing timed out'}),
                             ('missing file', {'checked_at': CHECKED, 'notices': [], 'programs': [],
                                               'error': '성장금융 수집 파일 없음 또는 깨짐; 이전 자료 유지'})):
            with self.subTest(growth=name):
                data, _ = prepare(self.data, self.report(growth=report))
                self.assertEqual(rendered({p['id']: p for p in data['programs'] if p['institution_id'] == 'kgrowth'}),
                                 rendered(growth))
                self.assertEqual(data['tracked_notices'], self.data['tracked_notices'])
                self.assertEqual(data['kgrowth_offering_terms'], self.data['kgrowth_offering_terms'])
                self.assertEqual(data['source_status']['kgrowth']['state'], 'kept_previous')
                for i in PRIORITY:
                    self.assertEqual(self.program(data, i)['title'], self.changed[i]['title'])

    def test_an_empty_growth_result_without_a_recorded_failure_still_stops(self):
        # '까닭 없는 빈 결과는 지금처럼 멈춥니다', even when the other institutions were read.
        for name, report in (('empty', {'checked_at': CHECKED, 'notices': [], 'programs': []}),
                             ('no programs', {**self.growth_report, 'programs': []})):
            with self.subTest(growth=name):
                with self.assertRaises(ValueError):
                    prepare(self.data, self.report(growth=report))

    def test_last_read_time_survives_a_failure(self):
        data, _ = prepare(self.data, self.report())
        later = {**self.report(failed=('ktcu',)), 'checked_at': '2027-01-02T02:00:00+00:00'}
        after, _ = prepare(data, later)
        self.assertEqual(after['source_status']['ktcu']['last_read_at'], CHECKED)
        self.assertEqual(after['source_status']['ktcu']['checked_at'], '2027-01-02T02:00:00+00:00')
        self.assertEqual(after['source_status']['kexim']['last_read_at'], '2027-01-02T02:00:00+00:00')

    def test_nothing_read_saves_nothing(self):
        growth = {'checked_at': CHECKED, 'notices': [], 'error': 'growth listing timed out'}
        with self.assertRaises(ValueError):
            prepare(self.data, self.report(growth=growth, failed=PRIORITY))
        # Recorded growth failure and empty priority sources: nothing was read, nothing is saved.
        report = self.report(growth={'checked_at': CHECKED, 'notices': [], 'error': 'x'})
        for i in PRIORITY:
            report['priority_sources'][i] = {'notices': [], 'holds': []}
        with self.assertRaises(ValueError):
            prepare(self.data, report)

    def test_receipt_counts_kept_growth_notices(self):
        import contextlib
        import io
        data, _ = prepare(self.data, self.report(growth={'checked_at': CHECKED, 'notices': [], 'error': 'x'}))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            print_receipt('a' * 24, {'checked_at': CHECKED, 'notices': []}, data)
        self.assertEqual(json.loads(output.getvalue())['notices'], len(self.data['tracked_notices']))


if __name__ == '__main__':
    unittest.main()
