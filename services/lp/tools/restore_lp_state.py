"""Put back a sealed copy of the LP stored state taken just before a save (manual only).

Two steps, run by hand from the restore-lp-state workflow:

    python3 services/lp/tools/restore_lp_state.py --show
        read only: the stored state's run id, updated time and fingerprint, and the copies
        on the lp-state-snapshots release (newest first)

    python3 services/lp/tools/restore_lp_state.py --restore state-<run>-<sha16>.bin \\
        --expect-fingerprint <fingerprint from --show> --confirm restore-lp-state
        under the publisher's lock: check the fingerprint, replace the row in one
        transaction, read it back and compare with the copy; any mismatch rolls back

Prints only run ids, times, fingerprints, asset names and sizes: never state content,
keys or storage replies.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))

import lp_report_offload as off  # noqa: E402
import lp_state_snapshot as snap  # noqa: E402


def store_from_env():
    return off.ReleaseStore(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_TOKEN'], release_tag=snap.RELEASE_TAG,
                            release_name=snap.RELEASE_NAME, release_body=snap.RELEASE_BODY)


def show(table, store):
    state = snap.current(table)
    release = store.ensure_release()
    copies = [c for c in snap.list_copies(store, release['id']) if c['name'].endswith('.bin')]
    return {'stored': state, 'copies': [{k: c[k] for k in ('name', 'run_id', 'created_at', 'size')} for c in copies]}


def main(argv=None, *, connect=None, store=None, key_loader=None, read_packed_state=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--show', action='store_true')
    mode.add_argument('--restore', metavar='ASSET')
    parser.add_argument('--expect-fingerprint')
    parser.add_argument('--confirm')
    args = parser.parse_args(argv)
    if connect is None or key_loader is None or read_packed_state is None:
        import publish_lp_programs as publisher
        from lp_state_storage import read_packed_state as reader
        connect = connect or publisher.connect
        key_loader = key_loader or publisher._offload_key
        read_packed_state = read_packed_state or reader
    store = store or store_from_env()
    try:
        if args.show:
            with connect() as conn:
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                conn.execute("SET LOCAL statement_timeout='120s'")
                result = show(snap.SqlStateTable(conn, read_packed_state), store)
        else:
            if args.confirm != snap.CONFIRM or not args.expect_fingerprint:
                parser.error(f'--restore needs --expect-fingerprint and --confirm {snap.CONFIRM}')
            copy = snap.open_copy(store, args.restore, key_loader())
            with connect() as conn:
                conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
                conn.execute("SET LOCAL lock_timeout='20s'")
                conn.execute("SET LOCAL statement_timeout='300s'")
                result = snap.restore(snap.SqlStateTable(conn, read_packed_state), copy,
                                      expect_fingerprint=args.expect_fingerprint, confirm=args.confirm)
    except snap.SnapshotError as error:
        print(f'::error title=LP state restore stopped::{error}')
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
