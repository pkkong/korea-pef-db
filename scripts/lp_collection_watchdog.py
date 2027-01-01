"""Detect a missed LP schedule start; never retry an existing failed run.

A started run is not enough: once the run for the due window has finished, its collect
job must have stored the publication ('Check the stored publication') and read it back
('Verify published page'). Otherwise the watchdog reports 'not_saved' and exits non-zero,
without starting another run.

GitHub delivers the hourly schedule only a few times a day and often hours late (12/29: none between
09:28 and 16:54 KST), so the check also runs when the newsletter watchdog ends: the database's own
clock starts that one at 09:05, 09:35, 10:05 and 10:35 KST to the second.

--slot is the other half: the collection's first job asks whether its slot is already stored, so a
schedule that arrives after the watchdog's run does not collect the same slot again.
"""
import argparse
import datetime as dt
import functools
import json
import os
import subprocess
import time

REPOSITORY = 'pkkong/korea-pef-db'
WORKFLOW = 'collect-kgrowth-programs.yml'
ACTIVE = ('queued', 'in_progress', 'waiting', 'pending', 'requested')
SOURCE_WORKFLOWS = frozenset((WORKFLOW, 'recover-lp-publication.yml', 'restore-lp-state.yml',
    'audit-lp-official-inventory.yml',
    'diagnose-lp-board-http.yml',
    'deploy-lp-source-worker.yml',
    'maintain-lp-report-storage.yml', 'offload-lp-report-archive.yml', 'inspect-lp-history.yml',
    'discover-lp-history.yml', 'collect-lp-history-bodies.yml',
    'discover-ktcu-history.yml', 'collect-lp-history-attachments.yml',
    'diagnose-lp-inventory-failures.yml', 'prepare-lp-history-publication.yml',
    'publish-lp-history.yml', 'plan-lp-history-attachments.yml',
    'collect-kgrowth-history-attachments.yml', 'probe-lp-history-reach.yml', 'probe-lp-shared-history.yml',
    'collect-lp-institution-history.yml', 'verify-lp-board-channel.yml', 'verify-lp-kgrowth-history.yml',
    'verify-lp-history-import.yml', 'publish-lp-history-import.yml'))
UTC = dt.timezone.utc
EVENTS = ('schedule', 'workflow_dispatch', 'workflow_run')
UNATTENDED = 'scheduled_watchdog'
# 60 minutes: the last exact morning check is 75 minutes after the morning collection is due.
GRACE = dt.timedelta(minutes=60)
READ_TRIES, READ_PAUSE = 3, 5


class WatchdogError(Exception):
    pass


class Unsettled(WatchdogError):
    """A well-formed listing whose count and rows disagree: GitHub was still changing it."""


def timestamp(value):
    try:
        result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError()
        return result.astimezone(UTC)
    except (ValueError, TypeError, AttributeError):
        raise WatchdogError('invalid run timestamp') from None


def due_window(now):
    if now.tzinfo is None:
        raise WatchdogError('timezone required')
    now = now.astimezone(UTC)
    if now.weekday() >= 5:
        return None
    windows = [now.replace(hour=h, minute=20, second=0, microsecond=0)
               for h in (0, 6)]
    return next((w for w in reversed(windows)
                 if now >= w + GRACE), None)


def workflow_name(run):
    if not isinstance(run,dict):
        raise WatchdogError('invalid run identity')
    path=run.get('path','')
    if isinstance(path,str) and path.startswith('dynamic/'):
        return path  # GitHub-managed Pages jobs do not use the LP source queue.
    if (not isinstance(path,str) or not path.startswith('.github/workflows/')
            or '/' in path[len('.github/workflows/'):] or not path.endswith(('.yml','.yaml'))):
        raise WatchdogError('invalid workflow path')
    return path.rsplit('/',1)[1]


def validate_run(run, now):
    if not isinstance(run, dict) or type(run.get('id')) is not int or run['id'] <= 0:
        raise WatchdogError('invalid run identity')
    repository=run.get('repository')
    if not isinstance(repository,dict) or repository.get('full_name') != REPOSITORY:
        raise WatchdogError('unexpected run repository')
    name=workflow_name(run)
    if not isinstance(run.get('head_branch'), str) or not run['head_branch']:
        raise WatchdogError('invalid run ref')
    if run.get('status') not in (*ACTIVE, 'completed'):
        raise WatchdogError('unknown run status')
    created = timestamp(run.get('created_at'))
    # A new run may be created while the bounded API snapshot is being read.
    # Reject implausible future data, not a legitimate concurrent start.
    if created > now + dt.timedelta(minutes=10):
        raise WatchdogError('future run timestamp')
    return name, created


def decide(now, collection_runs, active_runs):
    due = due_window(now)
    if due is None:
        return {'decision': 'skip', 'reason': 'no_due_window'}
    now = now.astimezone(UTC)
    covered = False
    for run in collection_runs:
        name, created = validate_run(run, now)
        if name != WORKFLOW:
            raise WatchdogError('unexpected collection workflow')
        event = run.get('event')
        if not isinstance(event,str) or not event:
            raise WatchdogError('invalid collection event')
        if (run['head_branch'] == 'main' and event in ('schedule','workflow_dispatch')
                and created >= due - dt.timedelta(minutes=30)):
            covered = True
    for run in active_runs:
        if workflow_name(run) not in SOURCE_WORKFLOWS:
            continue  # Sibling services do not participate in LP source health.
        name, _ = validate_run(run, now)
        if run['status'] not in ACTIVE:
            raise WatchdogError('non-active run in active response')
        if name in SOURCE_WORKFLOWS:
            return {'decision': 'skip', 'reason': 'source_queue_active', 'due': due.isoformat()}
    return {'decision': 'skip' if covered else 'dispatch',
            'reason': 'window_covered' if covered else 'missed_start', 'due': due.isoformat()}


def gh_api(endpoint, *, dispatch=False):
    command = ['gh', 'api', '--method', 'POST' if dispatch else 'GET', endpoint]
    if dispatch:
        origin = 'manual_watchdog' if os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch' else UNATTENDED
        command += ['-f', 'inputs[watchdog_origin]='+origin, '-f', 'ref=main']
    try:
        result = subprocess.run(command, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise WatchdogError('GitHub API unavailable') from None
    if result.returncode or len(result.stdout) > 4 * 1024 * 1024:
        raise WatchdogError('GitHub API failed')
    if dispatch:
        return None
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise WatchdogError('invalid GitHub API response') from None


def patient(api, pause=time.sleep):
    """Read again after a failed answer (12/30 03:16: one bad answer lost the morning). A start is sent once."""
    def call(endpoint, **kwargs):
        for left in range(READ_TRIES - 1, -1, -1):
            try:
                return api(endpoint, **kwargs)
            except WatchdogError:
                if kwargs.get('dispatch') or not left:
                    raise
                pause(READ_PAUSE)
    return call


def settled(read):
    """Read a whole listing again when its count and its rows disagree (2027-01-01 07:19: one such answer
    failed the check). `patient` cannot see this: each answer by itself was good. Reading only, never a start."""
    @functools.wraps(read)
    def again(*args):
        for left in range(READ_TRIES - 1, -1, -1):
            try:
                return read(*args)
            except Unsettled:
                if not left:
                    raise
                time.sleep(READ_PAUSE)
    return again


@settled
def read_runs(endpoint, api):
    rows = []
    for page in (1, 2):
        data = api(f'{endpoint}&per_page=100&page={page}')
        if not isinstance(data, dict) or type(data.get('total_count')) is not int or data['total_count'] < 0:
            raise WatchdogError('invalid run listing')
        batch = data.get('workflow_runs')
        if not isinstance(batch, list) or len(batch) > 100:
            raise WatchdogError('invalid run listing')
        rows.extend(batch)
        if len(batch) < 100:
            if len(rows) < data['total_count']:
                raise Unsettled('incomplete run listing')
            return rows
    raise WatchdogError('run listing page limit')


@settled
def recent_collection_runs(endpoint, api, now):
    # The most recent page is enough to establish whether this window has
    # started and to inspect the latest prior failure, even after a weekend.
    data=api(endpoint+'&per_page=100')
    if not isinstance(data,dict) or type(data.get('total_count')) is not int:
        raise WatchdogError('invalid collection listing')
    rows=data.get('workflow_runs')
    if not isinstance(rows,list) or data['total_count']<0:
        raise WatchdogError('invalid collection listing')
    if len(rows)!=min(data['total_count'],100):
        raise Unsettled('incomplete collection listing')
    dates=[validate_run(r,now)[1] for r in rows]
    if dates!=sorted(dates,reverse=True):
        raise WatchdogError('unordered collection listing')
    return rows


def prior_start_failed(base, rows, api):
    trusted=[r for r in rows if r['head_branch']=='main' and r.get('event') in ('schedule','workflow_dispatch')]
    if not trusted or trusted[0].get('conclusion')!='failure':
        return False
    jobs=api(f"{base}/runs/{trusted[0]['id']}/jobs?filter=latest&per_page=100")
    if (not isinstance(jobs,dict) or type(jobs.get('total_count')) is not int
            or not isinstance(jobs.get('jobs'),list) or jobs['total_count']!=len(jobs['jobs'])
            or jobs['total_count']>100):
        raise WatchdogError('invalid prior job evidence')
    if not jobs['jobs']:
        return True
    for job in jobs['jobs']:
        if not isinstance(job,dict) or not isinstance(job.get('steps'),list):
            raise WatchdogError('invalid prior job evidence')
        if job.get('conclusion')=='failure' and not job['steps']:
            return True  # Provider/start failures require investigation, not repeated dispatches.
    return False


SAVE_JOB = 'collect'
# The Ubuntu save job runs only when 'collect' got no runner; either one saving counts.
FALLBACK_SAVE_JOB = 'collect-fallback'
SAVE_STEPS = ('Check the stored publication', 'Verify published page')
# The save job's first step; the fallback runs only when this never succeeded (got a runner
# but was cancelled before it, or got no runner at all).
STARTED_STEP = 'Mark that the save job started'


def window_start(moment):
    """Start of the slot a run belongs to: 30 minutes before the latest collection time."""
    moment = moment.astimezone(UTC)
    starts = [moment.replace(hour=h, minute=50, second=0, microsecond=0) + dt.timedelta(days=d)
              for d, h in ((-1, 23), (0, 5), (0, 23))]
    return max(s for s in starts if s <= moment)


GAVE_UP_JOB = 'slot-not-saved'


def run_jobs(base, run, api):
    jobs = api(f"{base}/runs/{run['id']}/jobs?filter=latest&per_page=100")
    if (not isinstance(jobs, dict) or not isinstance(jobs.get('jobs'), list)
            or jobs.get('total_count') != len(jobs['jobs']) or len(jobs['jobs']) > 100):
        raise WatchdogError('invalid save evidence')
    return jobs


def gave_up(base, run, api):
    """The run read nothing because two earlier runs of its slot had stored nothing."""
    return any(isinstance(j, dict) and j.get('name') == GAVE_UP_JOB and j.get('conclusion') == 'failure'
               for j in run_jobs(base, run, api)['jobs'])


def save_steps(base, run, api):
    """How the save job's two checks ended; None when that job did not run."""
    jobs = run_jobs(base, run, api)
    collect = [j for j in jobs['jobs'] if isinstance(j, dict) and j.get('name') == SAVE_JOB]
    fallback = [j for j in jobs['jobs'] if isinstance(j, dict) and j.get('name') == FALLBACK_SAVE_JOB
                and j.get('conclusion') not in ('skipped', None) and j.get('steps')]
    if len(fallback) == 1 and len(collect) == 1 and not any(
            isinstance(step, dict) and step.get('name') == STARTED_STEP and step.get('conclusion') == 'success'
            for step in collect[0].get('steps') or []):
        collect = fallback
    if len(collect) != 1 or not collect[0].get('steps') or not isinstance(collect[0]['steps'], list):
        return None
    ended = {step.get('name'): step.get('conclusion') for step in collect[0]['steps'] if isinstance(step, dict)}
    return {name: ended.get(name) for name in SAVE_STEPS}


def saved(steps):
    """Stored and read back. The second check is skipped only when automatic static upload is on."""
    return bool(steps) and steps[SAVE_STEPS[0]] == 'success' and steps[SAVE_STEPS[1]] in ('success', 'skipped')


def trusted_runs(rows, since):
    return [r for r in rows if r['head_branch'] == 'main' and r.get('event') in ('schedule', 'workflow_dispatch')
            and timestamp(r['created_at']) >= since]


def save_result(base, rows, due, api):
    """Whether any trusted run of this window stored and read back its publication."""
    trusted = trusted_runs(rows, due - dt.timedelta(minutes=30))
    if not trusted:
        return {}
    for run in trusted:
        if run['status'] != 'completed':
            return {'save': 'running', 'save_run': run['id']}
    first = None
    for run in trusted:       # newest first; a late schedule that ended at the slot check saved nothing itself
        steps = save_steps(base, run, api)
        if saved(steps):
            return {'save': 'saved', 'save_run': run['id']}
        if first and (first['save_detail'] != 'collect job did not run' or not steps):
            continue          # name the newest run that tried to save, not one that ended at the slot check
        first = {'save': 'not_saved', 'save_run': run['id'], 'save_detail': 'collect job did not run' if not steps
                          else ', '.join(f'{name}: {steps[name] or "not run"}' for name in SAVE_STEPS)}
    return first


def slot_decision(*, now, run_id, event, origin, api=gh_api):
    """Whether this collection run should read the sources: not when its slot is already stored.

    A person's run always goes on. A slot whose earlier run stored nothing is read once more, not twice."""
    if event == 'workflow_dispatch' and origin != UNATTENDED:
        return {'run': True, 'reason': 'started_by_a_person'}
    base = f'repos/{REPOSITORY}/actions'
    rows = recent_collection_runs(f'{base}/workflows/{WORKFLOW}/runs?branch=main', api, now)
    mine = next((r for r in rows if r['id'] == run_id), None)
    if mine is None:
        raise WatchdogError('this run is not in the listing')
    created = timestamp(mine['created_at'])
    earlier = [r for r in trusted_runs(rows, window_start(created))
               if r['id'] != run_id and (timestamp(r['created_at']), r['id']) < (created, run_id)]
    for run in earlier:
        steps = save_steps(base, run, api)
        if saved(steps):
            return {'run': False, 'reason': 'slot_already_stored', 'by': run['id']}
    if len(earlier) > 1:
        return {'run': False, 'reason': 'slot_already_tried_twice', 'tried': [r['id'] for r in earlier]}
    return {'run': True, 'reason': 'earlier_run_stored_nothing' if earlier else 'first_in_slot'}


def run_watchdog(*, now, repository, ref, event, dry_run=True, api=gh_api):
    if repository != REPOSITORY or ref != 'refs/heads/main' or event not in EVENTS:
        return {'decision': 'skip', 'reason': 'untrusted_context'}
    if due_window(now) is None:
        return {'decision': 'skip', 'reason': 'no_due_window'}
    base = f'repos/{REPOSITORY}/actions'
    collection = recent_collection_runs(f'{base}/workflows/{WORKFLOW}/runs?branch=main',api,now)
    active = []
    for status in ACTIVE:
        active.extend(read_runs(f'{base}/runs?status={status}', api))
    decision = decide(now, collection, active)
    if decision.get('reason') == 'window_covered':
        decision.update(save_result(base, collection, due_window(now), api))
    if decision['decision'] == 'dispatch':
        if prior_start_failed(base,collection,api):
            return {'decision':'skip','reason':'prior_run_did_not_start','due':decision['due']}
        workflow=api(f'{base}/workflows/{WORKFLOW}')
        if (not isinstance(workflow,dict) or type(workflow.get('id')) is not int
                or workflow['id']<=0 or workflow.get('path')!='.github/workflows/'+WORKFLOW
                or not isinstance(workflow.get('state'),str)):
            raise WatchdogError('invalid collection workflow')
        if workflow['state']!='active':
            return {'decision':'skip','reason':'workflow_inactive','due':decision['due']}
        if dry_run:
            decision['decision'] = 'would_dispatch'
        else:
            api(f'{base}/workflows/{WORKFLOW}/dispatches', dispatch=True)
            decision['decision'] = 'dispatched'
    return decision


def slot_main():
    try:
        result = slot_decision(now=dt.datetime.now(UTC), run_id=int(os.environ.get('GITHUB_RUN_ID') or 0),
                               event=os.environ.get('GITHUB_EVENT_NAME'), origin=os.environ.get('WATCHDOG_ORIGIN') or '',
                               api=patient(gh_api))
    except WatchdogError as error:
        print(f'::warning title=Slot check failed::{error}; collecting anyway')
        result = {'run': True, 'reason': 'check_failed'}
    print(json.dumps(result, sort_keys=True))
    not_saved = result['reason'] == 'slot_already_tried_twice'
    if not_saved:
        tried = ', '.join(map(str, result['tried']))
        print(f'::error title=Nothing stored for this slot::runs {tried} stored nothing; not read again')
        note = f'## 이 시간대는 저장 없음\n\n앞선 실행 {tried}이(가) 저장하지 못했고, 다시 읽지 않았습니다. 직전 자료가 그대로 있습니다.\n'
    elif not result['run']:
        print(f"::notice title=Already collected::stored by run {result['by']}")
        note = f"## 이미 저장된 시간대\n\n실행 {result['by']}이(가) 저장했습니다. 다시 읽지 않았습니다.\n"
    if not result['run'] and os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as out:
            out.write(note)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            out.write(f"run={'true' if result['run'] else 'false'}\nnot_saved={'true' if not_saved else 'false'}\n")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', choices=('true', 'false'), default='true')
    parser.add_argument('--slot', action='store_true', help="the collection's first job: is this slot already stored?")
    args = parser.parse_args()
    if args.slot:
        return slot_main()
    try:
        decision = run_watchdog(now=dt.datetime.now(UTC),
            repository=os.environ.get('GITHUB_REPOSITORY'), ref=os.environ.get('GITHUB_REF'),
            event=os.environ.get('GITHUB_EVENT_NAME'), dry_run=args.dry_run == 'true', api=patient(gh_api))
    except WatchdogError as error:
        print(json.dumps({'decision': 'error', 'reason': 'verification_failed', 'detail': str(error)}))
        return 1
    print(json.dumps(decision, sort_keys=True))
    if decision.get('save') == 'not_saved':
        print(f"::error title=LP collection did not save::run {decision['save_run']}: "
              f"{decision.get('save_detail', '')}")
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
