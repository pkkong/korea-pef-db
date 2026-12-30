import copy
import datetime as dt
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from scripts import lp_collection_watchdog as w

NOW = dt.datetime(2026, 11, 5, 8, 5, tzinfo=w.UTC)


def run(created='2026-11-05T06:20:00Z', status='completed', name=w.WORKFLOW):
    return {'id': 123, 'repository': {'full_name': w.REPOSITORY},
            'path': '.github/workflows/' + name, 'created_at': created,
            'status': status, 'conclusion': 'failure', 'head_branch': 'main', 'event':'schedule'}


class FakeAPI:
    def __init__(self, collection=None, active=None, jobs=None):
        self.collection = collection or []
        self.active = active or []
        self.calls = []
        self.jobs=jobs if jobs is not None else [{'conclusion':'failure','steps':[{'name':'Collect official sources'}]}]

    def __call__(self, endpoint, **kwargs):
        self.calls.append((endpoint, kwargs))
        if kwargs.get('dispatch'):
            return None
        if endpoint.endswith('/workflows/'+w.WORKFLOW):
            return {'id':77,'path':'.github/workflows/'+w.WORKFLOW,'state':'active'}
        if '/jobs?' in endpoint:
            return {'total_count':len(self.jobs),'jobs':copy.deepcopy(self.jobs)}
        rows = self.collection if '/workflows/' in endpoint else [
            r for r in self.active if 'status=' + r['status'] + '&' in endpoint]
        return {'total_count': len(rows), 'workflow_runs': copy.deepcopy(rows)}


class WatchdogTests(unittest.TestCase):
    def invoke(self, api, **kwargs):
        args = dict(now=NOW, repository=w.REPOSITORY, ref='refs/heads/main',
                    event='schedule', dry_run=False, api=api)
        args.update(kwargs)
        return w.run_watchdog(**args)

    def test_grace_latest_window_and_weekend(self):
        for text, due in [('2026-11-05T01:49:59+00:00', None),
                          ('2026-11-05T01:50:00+00:00', 0),
                          ('2026-11-05T07:49:59+00:00', 0),
                          ('2026-11-05T07:50:00+00:00', 6),
                          ('2026-11-07T08:00:00+00:00', None)]:
            value = w.due_window(dt.datetime.fromisoformat(text))
            self.assertEqual(value.hour if value else None, due)
        with self.assertRaises(w.WatchdogError):
            w.due_window(NOW.replace(tzinfo=None))

    def test_failed_run_covers_window_and_earliest_boundary(self):
        for stamp, expected in [('2026-11-05T05:50:00Z', 'window_covered'),
                                ('2026-11-05T05:49:59Z', 'missed_start')]:
            self.assertEqual(w.decide(NOW, [run(stamp)], [])['reason'], expected)
        other = run()
        other['head_branch'] = 'feature'
        self.assertEqual(w.decide(NOW, [other], [])['decision'], 'dispatch')
        other=run();other['event']='pull_request'
        self.assertEqual(w.decide(NOW,[other],[])['decision'],'dispatch')

    def test_concurrent_creation_during_api_read_suppresses_duplicate_dispatch(self):
        api=FakeAPI(active=[run(created='2026-11-05T08:05:30Z',status='queued')])
        self.assertEqual(self.invoke(api)['reason'],'source_queue_active')
        self.assertFalse(any(kw for _,kw in api.calls))

    def test_shared_source_workflows_cannot_be_silently_omitted_from_guard(self):
        root=Path(__file__).resolve().parents[2]/'.github/workflows'
        observed={p.name for p in root.iterdir() if p.suffix in {'.yml','.yaml'}
                  if re.search(r'^\s*group:.*\blp-program-collection\b',p.read_text(),re.M)}
        self.assertIn(w.WORKFLOW,observed)
        self.assertFalse(observed-w.SOURCE_WORKFLOWS)

    def test_active_source_queue_skips_even_when_collection_missing(self):
        for status in w.ACTIVE:
            api = FakeAPI(active=[run(status=status, name='diagnose-lp-board-http.yml')])
            self.assertEqual(self.invoke(api)['reason'], 'source_queue_active')
            self.assertFalse(any(kw for _, kw in api.calls))

    def test_sibling_workflow_does_not_block_lp_and_disabled_collection_is_respected(self):
        sibling=run(status='in_progress',name='deploy-newsletter-vercel.yml')
        sibling.update(head_branch=None,created_at='unrelated invalid metadata')
        api=FakeAPI(active=[sibling])
        self.assertEqual(self.invoke(api)['decision'],'dispatched')
        sibling['path']='dynamic/pages/pages-build-deployment'
        self.assertEqual(self.invoke(FakeAPI(active=[sibling]))['decision'],'dispatched')
        original=FakeAPI()
        def inactive(endpoint,**kw):
            if endpoint.endswith('/workflows/'+w.WORKFLOW):
                return {'id':77,'path':'.github/workflows/'+w.WORKFLOW,'state':'disabled_manually'}
            return original(endpoint,**kw)
        self.assertEqual(self.invoke(inactive)['reason'],'workflow_inactive')
        self.assertFalse(any(kw for _,kw in original.calls))

    def test_exact_dispatch_once_and_dry_run_never_posts(self):
        api = FakeAPI()
        self.assertEqual(self.invoke(api)['decision'], 'dispatched')
        posts = [(url, kw) for url, kw in api.calls if kw]
        self.assertEqual(posts, [(f'repos/{w.REPOSITORY}/actions/workflows/{w.WORKFLOW}/dispatches', {'dispatch': True})])
        api = FakeAPI()
        self.assertEqual(self.invoke(api, dry_run=True)['decision'], 'would_dispatch')
        self.assertFalse(any(kw for _, kw in api.calls))
        api = FakeAPI(collection=[run()])
        self.assertEqual(self.invoke(api)['reason'], 'window_covered')
        self.assertFalse(any(kw for _, kw in api.calls))

    def test_prior_provider_start_failure_is_not_repeated_in_a_new_window(self):
        old=run(created='2026-10-30T06:20:00Z')
        for jobs in ([],[{'conclusion':'failure','steps':[]}]):
            api=FakeAPI(collection=[old],jobs=jobs)
            self.assertEqual(self.invoke(api)['reason'],'prior_run_did_not_start')
            self.assertFalse(any(kw for _,kw in api.calls))
        api=FakeAPI(collection=[old])
        self.assertEqual(self.invoke(api)['decision'],'dispatched')

    def collect_job(self, stored='success', confirmed='success'):
        return {'name': 'collect', 'conclusion': 'failure', 'steps': [
            {'name': 'Mark that the save job started', 'conclusion': 'success'},
            {'name': 'Store evidence and publish verified pages', 'conclusion': 'success'},
            {'name': 'Check the stored publication', 'conclusion': stored},
            {'name': 'Verify published page', 'conclusion': confirmed}]}

    def test_started_run_must_also_have_saved(self):
        covered = run()
        cases = [([self.collect_job()], 'saved'),
                 ([self.collect_job(confirmed='skipped')], 'saved'),
                 ([self.collect_job(confirmed='failure')], 'not_saved'),
                 ([self.collect_job(stored='failure', confirmed='skipped')], 'not_saved'),
                 # 12/30: the collect job never got a runner, so it has no steps.
                 ([{'name': 'collect-ktcu', 'conclusion': 'failure', 'steps': [{'name': 'x'}]}], 'not_saved'),
                 ([], 'not_saved'),
                 # The macOS save job got no runner; the Ubuntu fallback saved instead.
                 ([{'name': 'collect', 'conclusion': 'cancelled', 'steps': []},
                   {**self.collect_job(), 'name': 'collect-fallback'}], 'saved'),
                 ([{'name': 'collect', 'conclusion': 'cancelled', 'steps': []},
                   {**self.collect_job(stored='failure'), 'name': 'collect-fallback'}], 'not_saved'),
                 # 12/31 QA: the macOS job got a runner but was cancelled before its first step
                 # (only 'Set up job'); the fallback saved, and that counts.
                 ([{'name': 'collect', 'conclusion': 'cancelled', 'steps': [
                     {'name': 'Set up job', 'conclusion': 'success'},
                     {'name': 'Mark that the save job started', 'conclusion': 'cancelled'}]},
                   {**self.collect_job(), 'name': 'collect-fallback'}], 'saved'),
                 # A fallback never replaces a macOS job that did run.
                 ([self.collect_job(stored='failure'), {**self.collect_job(), 'name': 'collect-fallback'}], 'not_saved')]
        for jobs, expected in cases:
            with self.subTest(expected=expected, jobs=jobs):
                api = FakeAPI(collection=[covered], jobs=jobs)
                result = self.invoke(api)
                self.assertEqual((result['decision'], result['reason'], result['save']), ('skip', 'window_covered', expected))
                self.assertFalse(any(kw for _, kw in api.calls))  # never starts another run

    def test_started_step_name_matches_the_save_jobs_first_step(self):
        text=(Path(__file__).resolve().parents[2]/'.github/workflows'/w.WORKFLOW).read_text()
        save=text[text.index('  collect:\n'):text.index('  collect-fallback:\n')]
        steps=save[save.index('    steps:\n'):]
        self.assertTrue(steps.split('- name: ',1)[1].startswith(w.STARTED_STEP+'\n'))

    def test_running_window_is_not_judged_yet(self):
        api = FakeAPI(collection=[run(status='in_progress')], jobs=[self.collect_job(stored='failure')])
        self.assertEqual(self.invoke(api)['save'], 'running')
        self.assertFalse(any('/jobs?' in endpoint for endpoint, _ in api.calls))

    def test_not_saved_fails_the_watchdog_run(self):
        import io
        from contextlib import redirect_stdout
        for save, code in (('saved', 0), ('not_saved', 1), (None, 0)):
            decision = {'decision': 'skip', 'reason': 'window_covered', 'save_run': 5, 'save_detail': 'd'}
            if save:
                decision['save'] = save
            out = io.StringIO()
            with patch.object(w, 'run_watchdog', return_value=decision), \
                    patch('sys.argv', ['watchdog']), redirect_stdout(out):
                self.assertEqual(w.main(), code)
            self.assertEqual('LP collection did not save' in out.getvalue(), code == 1)

    def test_untrusted_context_no_execution(self):
        for change in ({'repository': 'someone/fork'}, {'ref': 'refs/heads/dev'},
                       {'event': 'pull_request'}, {'event': 'pull_request_target'},
                       {'event': 'workflow_run'}):
            api = FakeAPI()
            self.assertEqual(self.invoke(api, **change)['reason'], 'untrusted_context')
            self.assertEqual(api.calls, [])

    def test_invalid_receipts_fail_before_dispatch(self):
        for change in ({'id': True}, {'id': 0}, {'id': '123'},
                       {'repository': {'full_name': 'wrong/repo'}},
                       {'repository': None},
                       {'created_at': '2026-11-05T09:00:00Z'},
                       {'created_at': '2026-11-05T06:20:00'},
                       {'head_branch': None}, {'status': 'unknown'},
                       {'path': '.github/workflows/../evil.yml'}):
            row = run(); row.update(change)
            api = FakeAPI(collection=[row])
            with self.assertRaises(w.WatchdogError):
                self.invoke(api)
            self.assertFalse(any(kw for _, kw in api.calls))

    def test_provider_error_and_pagination_limit_fail_closed(self):
        for payload in ({}, {'total_count': 101, 'workflow_runs': []},
                        {'total_count': 300, 'workflow_runs': [run()] * 100}):
            calls = []
            def api(endpoint, **kw):
                calls.append(kw)
                return payload
            with self.assertRaises(w.WatchdogError):
                self.invoke(api)
            self.assertLessEqual(len(calls), 3)
            self.assertFalse(any(calls))
        with patch.object(w.subprocess, 'run', side_effect=OSError('secret detail')):
            with self.assertRaisesRegex(w.WatchdogError, '^GitHub API unavailable$'):
                self.invoke(w.gh_api)

    def test_cli_transport_exact_ref_and_no_raw_error(self):
        with patch.object(w.subprocess, 'run') as execute:
            execute.return_value.returncode = 0
            execute.return_value.stdout = b''
            w.gh_api(f'repos/{w.REPOSITORY}/actions/workflows/{w.WORKFLOW}/dispatches', dispatch=True)
            self.assertEqual(execute.call_args.args[0][-2:], ['-f', 'ref=main'])
            self.assertEqual(execute.call_args.kwargs['timeout'], 30)
            execute.return_value.returncode = 1
            execute.return_value.stderr = b'secret token'
            with self.assertRaisesRegex(w.WatchdogError, '^GitHub API failed$'):
                w.gh_api('test')

    def test_watchdog_dispatch_records_parent_trigger_without_changing_ref_or_guards(self):
        for event, expected in (('schedule', 'scheduled_watchdog'), ('workflow_dispatch', 'manual_watchdog')):
            with self.subTest(event=event), patch.dict(w.os.environ, {'GITHUB_EVENT_NAME': event}), \
                 patch.object(w.subprocess, 'run') as execute:
                execute.return_value.returncode = 0
                execute.return_value.stdout = b''
                w.gh_api('dispatch', dispatch=True)
                self.assertIn('inputs[watchdog_origin]='+expected, execute.call_args.args[0])
                self.assertEqual(execute.call_args.args[0][-2:], ['-f', 'ref=main'])


if __name__ == '__main__':
    unittest.main()
