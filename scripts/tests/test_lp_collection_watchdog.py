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
        for text, due in [('2026-11-05T01:19:59+00:00', None),
                          ('2026-11-05T01:20:00+00:00', 0),
                          ('2026-11-05T07:19:59+00:00', 0),
                          ('2026-11-05T07:20:00+00:00', 6),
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

    def test_a_late_run_that_ended_at_the_slot_check_does_not_hide_the_save(self):
        late, first = run('2026-11-05T07:40:00Z'), run('2026-11-05T06:20:00Z')
        late['id'] = 124
        jobs = {124: [{'name': 'collect', 'conclusion': 'skipped', 'steps': []}], 123: [self.collect_job()]}
        api = FakeAPI(collection=[late, first])
        read = lambda endpoint, **kw: ({'total_count': 1, 'jobs': jobs[int(re.search(r'/runs/(\d+)/', endpoint)[1])]}
                                       if '/jobs?' in endpoint else api(endpoint, **kw))
        self.assertEqual((self.invoke(read)['save'], self.invoke(read)['save_run']), ('saved', 123))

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
                       {'event': 'repository_dispatch'}):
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
            with self.assertRaises(w.WatchdogError), patch.object(w.time, 'sleep'):
                self.invoke(api)
            self.assertLessEqual(len(calls), 3)
            self.assertFalse(any(calls))

    def test_a_listing_that_disagrees_with_its_count_is_read_again_and_never_starts_twice(self):
        for listing in ('/workflows/' + w.WORKFLOW + '/runs?', '/runs?status=queued', '/runs?status=in_progress'):
            for wrong in (1, w.READ_TRIES - 1, w.READ_TRIES):
                with self.subTest(listing=listing, wrong=wrong):
                    good, left = FakeAPI(), [wrong]
                    def api(endpoint, **kw):
                        if listing in endpoint and not kw and left[0]:
                            left[0] -= 1
                            return {'total_count': 1, 'workflow_runs': []}
                        return good(endpoint, **kw)
                    with patch.object(w.time, 'sleep') as slept:
                        if wrong < w.READ_TRIES:
                            self.assertEqual(self.invoke(api, dry_run=False)['decision'], 'dispatched')
                        else:
                            with self.assertRaisesRegex(w.WatchdogError, '^incomplete'):
                                self.invoke(api, dry_run=False)
                    self.assertEqual([c.args for c in slept.call_args_list],
                                     [(w.READ_PAUSE,)] * min(wrong, w.READ_TRIES - 1))
                    self.assertEqual(sum(bool(kw) for _, kw in good.calls), 1 if wrong < w.READ_TRIES else 0)

    def test_a_malformed_listing_is_not_read_again(self):
        for payload in ({}, {'total_count': '1', 'workflow_runs': []}, {'total_count': 1, 'workflow_runs': None}):
            with patch.object(w.time, 'sleep') as slept, self.assertRaises(w.WatchdogError):
                self.invoke(lambda endpoint, **kw: payload, dry_run=False)
            slept.assert_not_called()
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


class StartedByTheExactClock(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[2] / '.github/workflows'

    def test_the_end_of_the_newsletter_watchdog_starts_a_missed_morning_once(self):
        for minute, expected in ((36, 'dispatched'), (6, None)):      # 10:36 and 10:06 KST
            api = FakeAPI()
            now = dt.datetime(2026, 12, 30, 1, minute, tzinfo=w.UTC)
            result = w.run_watchdog(now=now, repository=w.REPOSITORY, ref='refs/heads/main',
                                    event='workflow_run', dry_run=False, api=api)
            self.assertEqual(result['decision'], expected or 'skip')
            self.assertEqual(sum(bool(kw) for _, kw in api.calls), 1 if expected else 0)
        api = FakeAPI(collection=[run('2026-12-30T01:36:10Z', status='queued')])   # the next check
        self.assertEqual(w.run_watchdog(now=now.replace(hour=2), repository=w.REPOSITORY, ref='refs/heads/main',
                                        event='workflow_run', dry_run=False, api=api)['reason'], 'window_covered')
        self.assertFalse(any(kw for _, kw in api.calls))

    def test_the_trigger_names_a_workflow_that_exists_and_adds_no_schedule(self):
        text = (self.ROOT / 'lp-collection-watchdog.yml').read_text()
        name = re.search(r'workflows: \[(.+)\]', text)[1]
        self.assertIn(f'name: {name}\n', (self.ROOT / 'newsletter-watchdog.yml').read_text())
        self.assertEqual(re.findall(r"cron: '(.+)'", text), ['5 * * * 1-5'])
        self.assertIn("github.event.workflow_run.head_branch == 'main'", text)

    def test_unattended_origin(self):
        for event, origin in (('schedule', 'scheduled_watchdog'), ('workflow_run', 'scheduled_watchdog'),
                              ('workflow_dispatch', 'manual_watchdog')):
            with patch.dict('os.environ', {'GITHUB_EVENT_NAME': event}), patch.object(w.subprocess, 'run') as called:
                called.return_value.returncode, called.return_value.stdout = 0, b''
                w.gh_api('x', dispatch=True)
                self.assertIn('inputs[watchdog_origin]=' + origin, called.call_args.args[0])

    def test_a_bad_answer_is_read_again_and_a_start_is_sent_once(self):
        waits, answers = [], [w.WatchdogError('incomplete run listing'), 'read']
        def flaky(endpoint, **kw):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.assertEqual(w.patient(flaky, waits.append)('x'), 'read')
        self.assertEqual(waits, [w.READ_PAUSE])
        sent = []
        def refused(endpoint, **kw):
            sent.append(endpoint)
            raise w.WatchdogError('GitHub API failed')
        for kw, times in (({'dispatch': True}, 1), ({}, w.READ_TRIES)):
            sent.clear()
            with self.assertRaises(w.WatchdogError):
                w.patient(refused, waits.append)('x', **kw)
            self.assertEqual(len(sent), times)


class SlotTests(unittest.TestCase):
    """The collection's own first job: a slot that is stored is not read again."""
    SAVED = [{'name': 'collect', 'conclusion': 'success', 'steps': [
        {'name': 'Check the stored publication', 'conclusion': 'success'},
        {'name': 'Verify published page', 'conclusion': 'success'}]}]
    LOST = [{'name': 'collect', 'conclusion': 'cancelled', 'steps': []}]

    def decide(self, mine, earlier, jobs, event='schedule', origin=''):
        rows = [{**run(at), 'id': 500 - n} for n, at in enumerate([mine, *earlier])]
        api = FakeAPI(collection=rows)
        def read(endpoint, **kw):
            found = re.search(r'/runs/(\d+)/jobs', endpoint)
            return {'total_count': 1, 'jobs': jobs[499 - int(found[1])]} if found else api(endpoint, **kw)
        return w.slot_decision(now=dt.datetime(2026, 12, 30, 23, tzinfo=w.UTC), run_id=500, event=event, origin=origin, api=read)

    def test_a_late_morning_schedule_after_the_watchdogs_run_is_not_read_again(self):
        result = self.decide('2026-12-30T05:38:00Z', ['2026-12-30T01:36:00Z'], [self.SAVED])
        self.assertEqual((result['run'], result['reason'], result['by']), (False, 'slot_already_stored', 499))

    def test_the_other_slot_is_its_own(self):
        self.assertTrue(self.decide('2026-12-30T06:51:00Z', ['2026-12-30T01:36:00Z'], [self.SAVED])['run'])
        self.assertTrue(self.decide('2026-12-30T01:36:00Z', ['2026-12-29T07:25:00Z'], [self.SAVED])['run'])
        self.assertFalse(self.decide('2026-12-30T14:05:00Z', ['2026-12-30T06:51:00Z'], [self.SAVED])['run'])

    def test_a_slot_that_stored_nothing_is_read_once_more_and_not_twice(self):
        one = self.decide('2026-12-30T14:05:00Z', ['2026-12-30T06:51:00Z'], [self.LOST])
        self.assertEqual((one['run'], one['reason']), (True, 'earlier_run_stored_nothing'))
        two = self.decide('2026-12-30T16:05:00Z', ['2026-12-30T14:05:00Z', '2026-12-30T06:51:00Z'], [self.LOST, self.LOST])
        self.assertEqual((two['run'], two['reason']), (False, 'slot_already_tried_twice'))

    def test_a_person_always_reads_and_the_watchdog_does_not(self):
        args = ('2026-12-30T14:05:00Z', ['2026-12-30T06:51:00Z'], [self.SAVED], 'workflow_dispatch')
        self.assertTrue(self.decide(*args)['run'])
        self.assertTrue(self.decide(*args, origin='manual_watchdog')['run'])
        self.assertFalse(self.decide(*args, origin='scheduled_watchdog')['run'])

    def test_the_four_answers_of_the_slot_check(self):
        import io, tempfile
        from contextlib import redirect_stdout
        # stored / two failures / one failure / the check itself fails
        cases = (([self.SAVED], 'false', 'false', 'stored by run 499', '이미 저장된 시간대'),
                 ([self.LOST, self.LOST], 'false', 'true', 'runs 499, 498 stored nothing', '이 시간대는 저장 없음'),
                 ([self.LOST], 'true', 'false', 'earlier_run_stored_nothing', ''),
                 (w.WatchdogError('GitHub API failed'), 'true', 'false', 'collecting anyway', ''))
        for jobs, go, not_saved, said, summary in cases:
            earlier = ['2026-12-30T14:05:00Z', '2026-12-30T06:51:00Z'][:len(jobs) if isinstance(jobs, list) else 0]
            found = jobs if isinstance(jobs, Exception) else self.decide('2026-12-30T16:05:00Z', earlier, jobs)
            with self.subTest(said=said), tempfile.NamedTemporaryFile('r') as out, tempfile.NamedTemporaryFile('r') as page, \
                    redirect_stdout(io.StringIO()) as log, patch.object(w, 'slot_decision', side_effect=[found]), \
                    patch.dict('os.environ', {'GITHUB_OUTPUT': out.name, 'GITHUB_STEP_SUMMARY': page.name, 'GITHUB_RUN_ID': '500'}):
                self.assertEqual(w.slot_main(), 0)
                self.assertEqual(out.read(), f'run={go}\nnot_saved={not_saved}\n')
                self.assertIn(said, log.getvalue())
                self.assertEqual('Already collected' in log.getvalue(), jobs == [self.SAVED])
                written = page.read()
                self.assertTrue(summary in written if summary else not written)
                for number in ('499', '498') if not_saved == 'true' else ():
                    self.assertIn(number, written)

    def test_a_save_that_could_not_be_read_back_is_not_called_stored(self):
        unread = copy.deepcopy(self.SAVED)
        unread[0]['steps'][1]['conclusion'] = 'failure'
        self.assertEqual(self.decide('2026-12-30T14:05:00Z', ['2026-12-30T06:51:00Z'], [unread])['reason'], 'earlier_run_stored_nothing')

    def test_a_slot_given_up_ends_the_run_as_a_failure(self):
        text = (Path(__file__).resolve().parents[2] / '.github/workflows' / w.WORKFLOW).read_text()
        job = text[text.index('  slot-not-saved:\n'):text.index('  collect-shared:\n')]
        self.assertIn("if: ${{ !cancelled() && needs.slot.outputs.not_saved == 'true' }}\n", job)
        self.assertIn('          exit 1\n', job)
        self.assertIn('      not_saved: ${{ steps.slot.outputs.not_saved }}\n', text)

    def test_every_job_waits_for_the_slot_check(self):
        text = (Path(__file__).resolve().parents[2] / '.github/workflows' / w.WORKFLOW).read_text()
        jobs = dict(re.findall(r'^  ([a-z-]+):\n((?:    .*\n|\n|  #.*\n)+)', text[text.index('\njobs:\n'):], re.M))
        self.assertIn('slot', jobs)
        for name, body in jobs.items():
            if name in ('slot', 'slot-not-saved', 'collect-fallback', 'check-public-lp', 'deploy-static-lp', 'verify-static-lp') or name.endswith('-retry'):
                continue           # these follow a job that waited for the check
            with self.subTest(job=name):
                self.assertRegex(body, r'needs: (?:slot|\[slot, .+\])\n')
                self.assertIn("if: ${{ !cancelled() && needs.slot.outputs.run != 'false' }}\n", body)



class OneMorning(unittest.TestCase):
    """A morning played through: the newsletter watchdog ends four times, GitHub's schedule comes when it comes."""
    ENDS = ('00:06', '00:36', '01:06', '01:36')          # 09:06 to 10:36 KST

    def play(self, schedule, saves=True, minutes=40, checks=(), everything=False):
        at = lambda clock: dt.datetime.fromisoformat(f'2026-12-30T{clock}:00+00:00')
        events = sorted([(at(c), 'check') for c in (*self.ENDS, *checks)] + [(at(c), 'schedule') for c in schedule])
        runs, free = [], at('00:00')                     # runs of the collection never overlap: `free` is when the last ends
        def jobs(run):
            done = [{'name': n, 'conclusion': 'success'} for n in w.SAVE_STEPS] if run['collected'] and saves else []
            rows = [{'name': 'collect', 'conclusion': 'success' if done else 'skipped', 'steps': done}]
            if not saves:
                rows.append({'name': 'slot-not-saved', 'conclusion': 'failure', 'steps': [{'name': 'x', 'conclusion': 'failure'}]})
            return {'total_count': len(rows), 'jobs': rows}
        def github(now):
            rows = [{**r, 'status': 'completed' if r['ends'] and r['ends'] <= now else 'queued'} for r in reversed(runs)]
            listing = FakeAPI(collection=rows, active=[r for r in rows if r['status'] == 'queued'])
            def api(endpoint, **kw):
                found = re.search(r'/runs/(\d+)/jobs', endpoint)
                return jobs(next(r for r in runs if r['id'] == int(found[1]))) if found else listing(endpoint, **kw)
            return api
        def start(now, event, origin=''):
            nonlocal free
            mine = {**run(now.isoformat(), status='queued'), 'id': len(runs) + 1, 'event': event, 'conclusion': 'success' if saves else 'failure',
                    'collected': False, 'ends': None, 'origin': origin}
            runs.append(mine)
            begins = max(now, free)
            mine['collected'] = w.slot_decision(now=begins, run_id=mine['id'], event=event, origin=origin, api=github(begins))['run']
            free = mine['ends'] = begins + dt.timedelta(minutes=minutes if mine['collected'] else 1)
        for now, what in events:
            if what == 'schedule':
                start(now, 'schedule')
            elif w.run_watchdog(now=now, repository=w.REPOSITORY, ref='refs/heads/main', event='workflow_run',
                                dry_run=False, api=github(now))['decision'] == 'dispatched':
                start(now, 'workflow_dispatch', w.UNATTENDED)
        return [(r['origin'] or r['event'], r['collected']) for r in runs] if everything else [
            (r['origin'] or r['event']) for r in runs if r['collected']]

    def test_the_morning_is_collected_exactly_once_whenever_the_schedule_comes(self):
        for schedule, by in (((), w.UNATTENDED), (('00:24',), 'schedule'), (('01:35',), 'schedule'), (('01:36',), None),
                             (('01:37',), w.UNATTENDED), (('02:10',), w.UNATTENDED), (('05:38',), w.UNATTENDED)):
            with self.subTest(schedule=schedule):
                collected = self.play(schedule)
                self.assertEqual(len(collected), 1)
                self.assertIn(collected[0], (by,) if by else ('schedule', w.UNATTENDED))

    def test_a_morning_that_stored_nothing_is_read_at_most_twice(self):
        self.assertEqual(self.play(('02:10', '03:10', '05:38'), saves=False), [w.UNATTENDED, 'schedule'])

    def test_a_failed_run_never_calls_the_watchdog_into_more_collections(self):
        # late schedules and a check every half hour until the slot ends at 14:50 KST
        checks = [f'{h:02}:{m:02}' for h in range(2, 6) for m in (6, 36)]
        runs = self.play(('02:10', '03:10', '04:10', '05:38'), saves=False, checks=checks, everything=True)
        self.assertEqual([r for r in runs if r[1]], [(w.UNATTENDED, True), ('schedule', True)])       # read twice, no more
        self.assertEqual([r for r in runs if r[0] == w.UNATTENDED], [(w.UNATTENDED, True)])           # started by it once
        self.assertEqual(len(runs), 5)
        # and the next slot is not held back by the failure
        later = self.play(('02:10', '03:10'), saves=False, checks=('07:26',), everything=True)
        self.assertEqual(later[-1], (w.UNATTENDED, True))

    def test_the_check_follows_however_the_newsletter_watchdog_ended(self):
        text = (Path(__file__).resolve().parents[2] / '.github/workflows/lp-collection-watchdog.yml').read_text()
        self.assertIn('    types: [completed]\n', text)      # success, failure or cancelled alike
        self.assertNotIn('conclusion', text)                   # and no step or job asks which


if __name__ == '__main__':
    unittest.main()
