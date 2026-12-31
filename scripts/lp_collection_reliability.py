"""Read-only accounting of expected LP runs; manual recovery is not automation success."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path

try:
    from .lp_collection_watchdog import (
        ACTIVE, EVENTS, REPOSITORY, SAVE_STEPS, UTC, WORKFLOW, WatchdogError, gh_api,
        gave_up, patient, recent_collection_runs, save_steps, saved, timestamp, validate_run,
    )
except ImportError:
    from lp_collection_watchdog import (
        ACTIVE, EVENTS, REPOSITORY, SAVE_STEPS, UTC, WORKFLOW, WatchdogError, gh_api,
        gave_up, patient, recent_collection_runs, save_steps, saved, timestamp, validate_run,
    )


def expected_windows(now, count=6):
    if now.tzinfo is None or type(count) is not int or not 1 <= count <= 20:
        raise WatchdogError('invalid reliability window')
    now = now.astimezone(UTC)
    windows = []
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    while len(windows) < count:
        if day.weekday() < 5:
            for hour in (6, 0):
                due = day.replace(hour=hour, minute=20)
                if now >= due + dt.timedelta(minutes=90):
                    windows.append(due)
                    if len(windows) == count:
                        break
        day -= dt.timedelta(days=1)
    return list(reversed(windows))


def slot_of(due):
    """A slot runs from 30 minutes before its scheduled time to 30 minutes before the next one."""
    next_due = due.replace(hour=6) if due.hour == 0 else (due + dt.timedelta(days=1)).replace(hour=0)
    return due - dt.timedelta(minutes=30), next_due - dt.timedelta(minutes=30)


def ended_at_slot_check(now, runs, api):
    """Runs that read nothing: 'stored' when a run of the slot had stored it, 'not_saved' when none had."""
    base = f'repos/{REPOSITORY}/actions'
    found = {}
    for due in expected_windows(now):
        start, end = slot_of(due)
        stored, idle = False, []
        for run in runs:
            if run['head_branch'] != 'main' or run['status'] != 'completed' or not start <= timestamp(run['created_at']) < end:
                continue
            steps = save_steps(base, run, api)
            stored = stored or saved(steps)
            if steps is None and (run.get('conclusion') == 'success' or gave_up(base, run, api)):
                idle.append(run)
        for run in idle:
            found[run['id']] = 'stored' if stored and run.get('conclusion') == 'success' else 'not_saved'
    return found


def assess(now, runs, *, history_complete=True, ended_at_check=None):
    ended_at_check = ended_at_check or {}
    windows = expected_windows(now)
    observed = []
    for run in runs:
        name, created = validate_run(run, now)
        if name != WORKFLOW:
            raise WatchdogError('unexpected reliability workflow')
        if run['head_branch'] != 'main':
            continue
        attempt = run.get('run_attempt')
        if type(attempt) is not int or attempt < 1:
            raise WatchdogError('invalid run attempt')
        actor = run.get('actor')
        if not isinstance(actor, dict) or not isinstance(actor.get('login'), str):
            raise WatchdogError('invalid run actor')
        automatic = (attempt == 1 and (run.get('event') == 'schedule' or
            (run.get('event') == 'workflow_dispatch' and actor['login'] == 'github-actions[bot]'
             and run.get('display_title') == 'LP scheduled_watchdog')))
        if run['status'] == 'completed' and run.get('conclusion') not in {
                'success', 'failure', 'cancelled', 'timed_out', 'action_required',
                'neutral', 'skipped', 'stale', 'startup_failure'}:
            raise WatchdogError('invalid run conclusion')
        observed.append((run, created, automatic))
    oldest = min((created for _, created, _ in observed), default=now)
    rows = []
    for due in windows:
        start, end = slot_of(due)
        matches = [(run, automatic) for run, created, automatic in observed if start <= created < end]
        # A late schedule that found its slot stored is a success of the run that stored it, not its own.
        automatic = [run for run, auto in matches if auto and run['id'] not in ended_at_check]
        if not history_complete and oldest > start:
            state = 'history_incomplete'
        elif any(ended_at_check.get(run['id']) == 'not_saved' for run, _ in matches):
            state = 'not_saved'
        elif not automatic:
            state = 'manual_only' if matches else 'missing'
        elif any(run['status'] == 'completed' and run['conclusion'] != 'success' for run in automatic):
            state = 'failed'
        elif any(run['status'] in ACTIVE for run in automatic):
            state = 'running'
        else:
            state = 'ok'
        rows.append({'due': due.isoformat(), 'state': state,
                     'automatic_run_ids': [r['id'] for r in automatic],
                     'watchdog_run_ids': [r['id'] for r in automatic if r.get('event') == 'workflow_dispatch'],
                     'already_stored_run_ids': [r['id'] for r, auto in matches if auto and ended_at_check.get(r['id']) == 'stored'],
                     'not_saved_run_ids': [r['id'] for r, auto in matches if auto and ended_at_check.get(r['id']) == 'not_saved'],
                     'manual_or_rerun_ids': [r['id'] for r, auto in matches if not auto]})
    successful = sum(row['state'] == 'ok' for row in rows)
    return {'checked_at': now.astimezone(UTC).isoformat(), 'required_windows': 6,
            'successful_windows': successful, 'all_windows_ok': successful == 6,
            'windows': rows,
            'meaning': 'Recent scheduled operation, not market recall or current-release acceptance; manual runs do not fill automation gaps.'}


def markdown(report):
    labels = {'ok': '성공', 'failed': '실패', 'running': '실행 중', 'missing': '시작 기록 없음', 'not_saved': '자동 저장 없음',
              'manual_only': '수동 실행만 확인', 'history_incomplete': '실행 이력 부족'}
    lines = ['## LP 최근 자동 운영', '',
             f"최근 6회 예정 수집 중 성공 확인: **{report['successful_windows']}/6**", '',
             '| 예정 시각(KST) | 결과 | 예약 실행 | 감시가 시작 | 이미 저장돼 바로 끝남 | 저장 없음(더 읽지 않음) | 수동·재실행 |',
             '|---|---|---|---|---|---|---|']
    kst = dt.timezone(dt.timedelta(hours=9))
    for row in report['windows']:
        due = timestamp(row['due']).astimezone(kst).strftime('%m-%d %H:%M')
        link = lambda ident: f'[{ident}](https://github.com/{REPOSITORY}/actions/runs/{ident})'
        lines.append(f"| {due} | {labels[row['state']]} | " +
                     ', '.join(link(i) for i in row['automatic_run_ids'] if i not in row['watchdog_run_ids']) + ' | ' +
                     ', '.join(map(link, row['watchdog_run_ids'])) + ' | ' +
                     ', '.join(map(link, row['already_stored_run_ids'])) + ' | ' +
                     ', '.join(map(link, row['not_saved_run_ids'])) + ' | ' +
                     ', '.join(map(link, row['manual_or_rerun_ids'])) + ' |')
    lines += ['', '수동 복구는 자동 성공에 포함하지 않습니다. 시장 수집률이나 최신 코드의 검증 완료율이 아닙니다.', '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--markdown', type=Path, required=True)
    args = parser.parse_args()
    if (os.environ.get('GITHUB_REPOSITORY') != REPOSITORY or
            os.environ.get('GITHUB_REF') != 'refs/heads/main' or
            os.environ.get('GITHUB_EVENT_NAME') not in EVENTS):
        raise WatchdogError('untrusted reliability context')
    now = dt.datetime.now(UTC)
    api = patient(gh_api)
    runs = recent_collection_runs(f'repos/{REPOSITORY}/actions/workflows/{WORKFLOW}/runs?branch=main', api, now)
    # A full page can be truncated. Missing older history must not become success.
    report = assess(now, runs, history_complete=len(runs) < 100,
                    ended_at_check=ended_at_slot_check(now, runs, api))
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    args.markdown.write_text(markdown(report))
    print(json.dumps({'successful_windows': report['successful_windows'], 'required_windows': 6}))


if __name__ == '__main__':
    main()
