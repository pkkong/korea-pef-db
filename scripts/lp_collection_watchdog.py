"""Detect a missed LP schedule start; never retry an existing failed run.

A started run is not enough: once the run for the due window has finished, its collect
job must have stored the publication ('Check the stored publication') and read it back
('Verify published page'). Otherwise the watchdog reports 'not_saved' and exits non-zero,
without starting another run.
"""
import argparse
import datetime as dt
import json
import os
import subprocess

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


class WatchdogError(Exception):
    pass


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
                 if now >= w + dt.timedelta(minutes=90)), None)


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
        origin = 'scheduled_watchdog' if os.environ.get('GITHUB_EVENT_NAME') == 'schedule' else 'manual_watchdog'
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
                raise WatchdogError('incomplete run listing')
            return rows
    raise WatchdogError('run listing page limit')


def recent_collection_runs(endpoint, api, now):
    # The most recent page is enough to establish whether this window has
    # started and to inspect the latest prior failure, even after a weekend.
    data=api(endpoint+'&per_page=100')
    if not isinstance(data,dict) or type(data.get('total_count')) is not int:
        raise WatchdogError('invalid collection listing')
    rows=data.get('workflow_runs')
    if (not isinstance(rows,list) or data['total_count']<0
            or len(rows)!=min(data['total_count'],100)):
        raise WatchdogError('incomplete collection listing')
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


def save_result(base, rows, due, api):
    """Whether the newest trusted run of this window stored and read back its publication."""
    trusted = [r for r in rows if r['head_branch'] == 'main' and r.get('event') in ('schedule', 'workflow_dispatch')
               and timestamp(r['created_at']) >= due - dt.timedelta(minutes=30)]
    if not trusted:
        return {}
    latest = trusted[0]
    if latest['status'] != 'completed':
        return {'save': 'running', 'save_run': latest['id']}
    jobs = api(f"{base}/runs/{latest['id']}/jobs?filter=latest&per_page=100")
    if (not isinstance(jobs, dict) or not isinstance(jobs.get('jobs'), list)
            or jobs.get('total_count') != len(jobs['jobs']) or len(jobs['jobs']) > 100):
        raise WatchdogError('invalid save evidence')
    collect = [j for j in jobs['jobs'] if isinstance(j, dict) and j.get('name') == SAVE_JOB]
    fallback = [j for j in jobs['jobs'] if isinstance(j, dict) and j.get('name') == FALLBACK_SAVE_JOB
                and j.get('conclusion') not in ('skipped', None) and j.get('steps')]
    if len(fallback) == 1 and len(collect) == 1 and not any(
            isinstance(step, dict) and step.get('name') == STARTED_STEP and step.get('conclusion') == 'success'
            for step in collect[0].get('steps') or []):
        collect = fallback
    if len(collect) != 1 or not isinstance(collect[0].get('steps'), list):
        return {'save': 'not_saved', 'save_run': latest['id'], 'save_detail': 'collect job did not run'}
    steps = {step.get('name'): step.get('conclusion') for step in collect[0]['steps'] if isinstance(step, dict)}
    stored = steps.get(SAVE_STEPS[0]) == 'success'
    # 'skipped' only when automatic static upload is on; its own job checks the screen then.
    confirmed = steps.get(SAVE_STEPS[1]) in ('success', 'skipped')
    if stored and confirmed:
        return {'save': 'saved', 'save_run': latest['id']}
    return {'save': 'not_saved', 'save_run': latest['id'],
            'save_detail': ', '.join(f'{name}: {steps.get(name) or "not run"}' for name in SAVE_STEPS)}


def run_watchdog(*, now, repository, ref, event, dry_run=True, api=gh_api):
    if repository != REPOSITORY or ref != 'refs/heads/main' or event not in ('schedule', 'workflow_dispatch'):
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', choices=('true', 'false'), default='true')
    args = parser.parse_args()
    try:
        decision = run_watchdog(now=dt.datetime.now(UTC),
            repository=os.environ.get('GITHUB_REPOSITORY'), ref=os.environ.get('GITHUB_REF'),
            event=os.environ.get('GITHUB_EVENT_NAME'), dry_run=args.dry_run == 'true')
    except WatchdogError:
        print(json.dumps({'decision': 'error', 'reason': 'verification_failed'}))
        return 1
    print(json.dumps(decision, sort_keys=True))
    if decision.get('save') == 'not_saved':
        print(f"::error title=LP collection did not save::run {decision['save_run']}: "
              f"{decision.get('save_detail', '')}")
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
