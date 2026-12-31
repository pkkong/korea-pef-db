import copy
import datetime as dt
import unittest

from scripts import lp_collection_reliability as m

NOW = dt.datetime(2026, 11, 5, 8, tzinfo=m.UTC)


def run(ident, created, **kwargs):
    return {'id': ident, 'repository': {'full_name': m.REPOSITORY},
            'path': '.github/workflows/'+m.WORKFLOW, 'head_branch': 'main',
            'status': 'completed', 'conclusion': 'success', 'event': 'schedule',
            'created_at': created.isoformat(), 'run_attempt': 1,
            'actor': {'login': 'pkkong'}, **kwargs}


class ReliabilityTests(unittest.TestCase):
    def test_six_expected_weekday_slots_with_grace_and_weekend(self):
        windows = m.expected_windows(NOW)
        self.assertEqual(len(windows), 6)
        self.assertEqual(windows[0], NOW.replace(day=3, hour=0, minute=20))
        self.assertEqual(windows[-1], NOW.replace(hour=6, minute=20))
        saturday = NOW.replace(day=7, hour=12)
        self.assertEqual(m.expected_windows(saturday)[-1], NOW.replace(day=6, hour=6, minute=20))
        before_grace = NOW.replace(hour=7, minute=49)
        self.assertEqual(m.expected_windows(before_grace)[-1].hour, 0)
        with self.assertRaises(m.WatchdogError):
            m.expected_windows(NOW.replace(tzinfo=None))

    def test_only_six_distinct_automatic_successful_slots_pass(self):
        inputs = [run(i+1, due+dt.timedelta(minutes=15)) for i, due in enumerate(m.expected_windows(NOW))]
        before = copy.deepcopy(inputs)
        out = m.assess(NOW, inputs)
        self.assertTrue(out['all_windows_ok'])
        self.assertEqual(out['successful_windows'], 6)
        self.assertEqual(inputs, before)
        # A second success in the same slot does not fill a missing morning.
        inputs[-1]['created_at'] = inputs[-2]['created_at']
        self.assertEqual(m.assess(NOW, inputs)['successful_windows'], 5)

    def test_manual_recovery_and_manual_rerun_do_not_fill_automation_gap(self):
        due = m.expected_windows(NOW)[-1]
        manual = run(1, due, event='workflow_dispatch')
        rerun = run(2, due, run_attempt=2)
        last = m.assess(NOW, [manual, rerun])['windows'][-1]
        self.assertEqual(last['state'], 'manual_only')
        self.assertEqual(last['manual_or_rerun_ids'], [1, 2])
        bot = run(3, due, event='workflow_dispatch', actor={'login': 'github-actions[bot]'})
        self.assertEqual(m.assess(NOW, [bot])['windows'][-1]['state'], 'manual_only')
        bot['display_title'] = 'LP manual_watchdog'
        self.assertEqual(m.assess(NOW, [bot])['windows'][-1]['state'], 'manual_only')
        bot['display_title'] = 'LP scheduled_watchdog'
        self.assertEqual(m.assess(NOW, [bot])['windows'][-1]['state'], 'ok')
        forged = run(4, due, event='workflow_dispatch', display_title='LP scheduled_watchdog')
        self.assertEqual(m.assess(NOW, [forged])['windows'][-1]['state'], 'manual_only')

    def test_failed_cancelled_and_running_keep_failure_signals(self):
        due = m.expected_windows(NOW)[-1]
        for conclusion in ('failure', 'cancelled', 'timed_out', 'startup_failure'):
            with self.subTest(conclusion=conclusion):
                self.assertEqual(m.assess(NOW, [run(1, due, conclusion=conclusion)])['windows'][-1]['state'], 'failed')
        running = run(1, due, status='in_progress', conclusion=None)
        self.assertEqual(m.assess(NOW, [running])['windows'][-1]['state'], 'running')
        # A successful duplicate must not erase a failed run in the same slot.
        failed = run(2, due, conclusion='failure')
        self.assertEqual(m.assess(NOW, [failed, run(3, due)])['windows'][-1]['state'], 'failed')

    def test_missing_and_unknown_history_differ(self):
        self.assertTrue(all(r['state'] == 'missing' for r in m.assess(NOW, [])['windows']))
        self.assertTrue(all(r['state'] == 'history_incomplete' for r in m.assess(NOW, [], history_complete=False)['windows']))
        due = m.expected_windows(NOW)[-1]
        self.assertEqual(m.assess(NOW, [run(1, due)], history_complete=False)['successful_windows'], 0)

    def test_other_ref_cannot_fill_slot_and_invalid_metadata_fails_closed(self):
        due = m.expected_windows(NOW)[-1]
        self.assertEqual(m.assess(NOW, [run(1, due, head_branch='feature')])['successful_windows'], 0)
        for update in ({'run_attempt': True}, {'actor': {}}, {'repository': {'full_name':'other/repo'}},
                       {'conclusion': 'unknown'}, {'path': '.github/workflows/sibling.yml'}):
            with self.subTest(update=update), self.assertRaises(m.WatchdogError):
                m.assess(NOW, [run(1, due, **update)])

    def test_markdown_is_internal_korean_schedule_evidence(self):
        out = m.markdown(m.assess(NOW, [run(42, m.expected_windows(NOW)[-1])]))
        self.assertIn('1/6', out)
        self.assertIn('11-05 15:20', out)
        self.assertIn('/actions/runs/42', out)
        self.assertIn('수동 복구는 자동 성공에 포함하지 않습니다', out)

    def test_who_started_a_run_is_recorded_apart(self):
        due = m.expected_windows(NOW)[-1]
        bot = dict(event='workflow_dispatch', actor={'login': 'github-actions[bot]'}, display_title='LP scheduled_watchdog')
        runs = [run(1, due), run(2, due, **bot), run(3, due, event='workflow_dispatch')]
        row = m.assess(NOW, runs)['windows'][-1]
        self.assertEqual((row['automatic_run_ids'], row['watchdog_run_ids'], row['manual_or_rerun_ids']), ([1, 2], [2], [3]))
        line = m.markdown(m.assess(NOW, runs)).split('| 11-05 15:20 |')[1].split('\n')[0].split(' | ')
        self.assertEqual([[f'[{n}]' in cell for n in (1, 2, 3)] for cell in line[1:]],
                         [[True, False, False], [False, True, False], [False, False, False], [False, False, False], [False, False, True]])

    def test_a_schedule_that_found_a_persons_save_is_not_an_automatic_success(self):
        due = m.expected_windows(NOW)[-1]
        runs = [run(1, due, event='workflow_dispatch'), run(2, due + dt.timedelta(minutes=30))]
        def api(endpoint):
            steps = [{'name': n, 'conclusion': 'success'} for n in m.SAVE_STEPS] if '/runs/1/' in endpoint else []
            return {'total_count': 1, 'jobs': [{'name': 'collect', 'conclusion': 'success' if steps else 'skipped', 'steps': steps}]}
        ended = m.ended_at_slot_check(NOW, runs, api)
        self.assertEqual(ended, {2: 'stored'})
        row = m.assess(NOW, runs, ended_at_check=ended)['windows'][-1]
        self.assertEqual((row['state'], row['already_stored_run_ids']), ('manual_only', [2]))

    def test_a_slot_given_up_is_counted_as_not_stored(self):
        due = m.expected_windows(NOW)[-1]
        runs = [run(n, due + dt.timedelta(minutes=20 * n), conclusion='failure') for n in (1, 2, 3)]
        for ending in ('failure', 'success'):       # a run that read nothing and says success is not taken as stored either
            runs[2]['conclusion'] = ending
            def api(endpoint):
                tried = '/runs/3/' not in endpoint
                jobs = [{'name': 'collect', 'conclusion': 'failure' if tried else 'skipped',
                         'steps': [{'name': m.SAVE_STEPS[0], 'conclusion': 'failure'}] if tried else []}]
                if not tried and ending == 'failure':
                    jobs.append({'name': 'slot-not-saved', 'conclusion': 'failure', 'steps': []})
                return {'total_count': len(jobs), 'jobs': jobs}
            with self.subTest(ending=ending):
                ended = m.ended_at_slot_check(NOW, runs, api)
                self.assertEqual(ended, {3: 'not_saved'})
                report = m.assess(NOW, runs, ended_at_check=ended)
                row = report['windows'][-1]
                self.assertEqual((row['state'], row['automatic_run_ids'], row['already_stored_run_ids'], row['not_saved_run_ids']),
                                 ('not_saved', [1, 2], [], [3]))
                self.assertEqual(report['successful_windows'], 0)
                self.assertIn('| 11-05 15:20 | 자동 저장 없음 |', m.markdown(report))


if __name__ == '__main__':
    unittest.main()
