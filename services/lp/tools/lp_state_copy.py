"""Sealed copies of the LP stored state, before each save and before a restore (lp_state_snapshot).

    seal    --out DIR --local FILE   read the stored state (read only), seal it into DIR
                                     (state.sealed, state.json) and open it again; FILE, which
                                     stays on the runner, notes the run id the copy is of
    confirm --made DIR --back DIR --local FILE
                                     the artifact downloaded back equals the copy made; only
                                     then FILE is marked confirmed and the save may write
    preview --copy DIR               read only: what a restore of this copy would change
                                     (counts and fingerprints) and the token restore needs
    restore --copy DIR --expect-fingerprint FP --token T --confirm restore-lp-state --local FILE
                                     FILE: the confirmed copy of the state this restore replaces
    age     --max-business-days N    error when the stored state has not changed for more than
                                     N weekdays (saves stopped, e.g. because no copy could be made)

Prints only program counts and fingerprints: never state content, run ids, keys or
database replies (the repository and its logs are public).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))

import lp_state_snapshot as snap  # noqa: E402

KST = timezone(timedelta(hours=9))


def _publisher():
    import publish_lp_programs as publisher
    from lp_state_storage import read_packed_state
    return publisher.connect, publisher._offload_key, read_packed_state


def _read_only(conn):
    conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
    conn.execute("SET LOCAL statement_timeout='120s'")


def business_days_between(earlier: date, later: date) -> int:
    days, day = 0, earlier
    while day < later:
        day += timedelta(days=1)
        if day.weekday() < 5:
            days += 1
    return days


def main(argv=None, *, connect=None, key_loader=None, read_packed_state=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='mode', required=True)
    seal = sub.add_parser('seal')
    seal.add_argument('--out', type=Path, required=True)
    seal.add_argument('--local', type=Path, required=True)
    confirm = sub.add_parser('confirm')
    confirm.add_argument('--made', type=Path, required=True)
    confirm.add_argument('--back', type=Path, required=True)
    confirm.add_argument('--local', type=Path, required=True)
    preview = sub.add_parser('preview')
    preview.add_argument('--copy', type=Path, required=True)
    restore = sub.add_parser('restore')
    restore.add_argument('--copy', type=Path, required=True)
    restore.add_argument('--expect-fingerprint', required=True)
    restore.add_argument('--token', required=True)
    restore.add_argument('--confirm', required=True)
    restore.add_argument('--local', type=Path, required=True)
    age = sub.add_parser('age')
    age.add_argument('--max-business-days', type=int, default=2)
    args = parser.parse_args(argv)
    if args.mode != 'confirm' and None in (connect, key_loader, read_packed_state):
        connect, key_loader, read_packed_state = _publisher()
    try:
        if args.mode == 'seal':
            with connect() as conn:
                _read_only(conn)
                row = snap.SqlStateTable(conn, read_packed_state).read()
            if row is None:
                raise snap.SnapshotError('no stored state to copy')
            card, run_id = snap.take(row, key_loader(), args.out)
            args.local.write_text(json.dumps({'run_id': run_id, 'state_fingerprint': card['state_fingerprint'],
                                              'confirmed': False}))
            print(f"sealed copy: {card['programs']} programs, state {card['state_fingerprint'][:16]}")
        elif args.mode == 'confirm':
            local = json.loads(args.local.read_text())
            _, card = snap.read_copy(args.made)
            if not snap.same_copy(args.made, args.back) or card['state_fingerprint'] != local['state_fingerprint']:
                raise snap.SnapshotError('the uploaded copy differs from the copy made')
            args.local.write_text(json.dumps({**local, 'confirmed': True}))
            print(f"uploaded copy confirmed: state {card['state_fingerprint'][:16]}")
        elif args.mode == 'preview':
            sealed, card = snap.read_copy(args.copy)
            copy = snap.open_sealed(sealed, card, key_loader())
            with connect() as conn:
                _read_only(conn)
                shown = snap.preview(snap.SqlStateTable(conn, read_packed_state), copy)
            print(json.dumps(shown, indent=1))
        elif args.mode == 'restore':
            local = json.loads(args.local.read_text()) if args.local.is_file() else {}
            if not local.get('confirmed') or not local.get('run_id'):
                raise snap.SnapshotError('the state this restore replaces has no confirmed copy; nothing replaced')
            sealed, card = snap.read_copy(args.copy)
            copy = snap.open_sealed(sealed, card, key_loader())
            with connect() as conn:
                conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
                conn.execute("SET LOCAL lock_timeout='20s'")
                conn.execute("SET LOCAL statement_timeout='300s'")
                done = snap.restore(snap.SqlStateTable(conn, read_packed_state), copy,
                                    expect_fingerprint=args.expect_fingerprint, token=args.token,
                                    confirm=args.confirm, pre_restore_run=local['run_id'])
            print(json.dumps(done, indent=1))
        else:
            with connect() as conn:
                _read_only(conn)
                row = conn.execute('SELECT updated_at FROM lp_program_private.program_state WHERE id=1').fetchone()
            if row is None:
                raise snap.SnapshotError('no stored state')
            today = (now or datetime.now(timezone.utc)).astimezone(KST).date()
            stalled = business_days_between(row[0].astimezone(KST).date(), today)
            if stalled > args.max_business_days:
                print(f'::error title=LP 저장 {stalled} 영업일째 멈춤::저장된 LP 상태가 {stalled} 영업일 동안 바뀌지 않았습니다. '
                      '저장 전 사본, 수집, 저장 단계를 확인하세요.')
                return 1
            print(f'stored state changed {stalled} business day(s) ago')
    except (snap.SnapshotError, OSError, ValueError, KeyError) as error:
        message = str(error) if isinstance(error, snap.SnapshotError) else type(error).__name__
        print(f'::error title=LP state copy stopped::{message}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
