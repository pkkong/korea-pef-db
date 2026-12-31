"""The first lines of a collection run's summary: was it stored, and does the stored state match?

Two separate results, each read from what the step itself wrote, never from the run's own mark:
the save (the publisher's status file) and the read-back (the stored check's result file).
Neither says anything about the public address. This never changes whether the run failed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

READ_BACK = {'matched': '일치', 'mismatched': '불일치', 'not_read': '못 함'}


def load(path: Path | None) -> dict:
    """A step that failed may leave no file, an empty one or half a one: all count as nothing written."""
    try:
        value = json.loads(path.read_text(encoding='utf-8')) if path else {}
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def saved(status: dict) -> str:
    """됨 / 안 됨 / 확인 못 함, with the run id and the number of programs."""
    phases = [p for p in status.get('phases') or [] if isinstance(p, dict)]
    names = [p.get('lp_phase') for p in phases]
    programs = status.get('programs') or next((p['programs'] for p in phases if p.get('programs')), None)
    number = f'사업 {programs}개' if programs else '사업 수 모름'
    if status.get('success'):
        return f"됨 (실행 번호 {status.get('publisher_run_id') or '모름'}, {number})"
    if 'publication_commit' in names:
        # Written only after the database confirmed the save; the receipt was then refused.
        return f'됨 (실행 번호 모름, {number}). 저장 영수증은 확인하지 못함'
    if names and names[-1] == 'public_state_storage':
        # Everything was sent, and no word came back on whether it was kept.
        return f'확인 못 함 (실행 번호 모름, {number}). 마지막 확정 단계에서 멈춤'
    return '안 됨 (직전 저장본 그대로)' if names else '안 됨 (저장을 시작하지 못함, 직전 저장본 그대로)'


def read_back(check: dict) -> str:
    return READ_BACK.get(check.get('result'), READ_BACK['not_read'])


def markdown(status: dict, check: dict) -> str:
    why = f" ({check['reason']})" if check.get('reason') and check.get('result') != 'matched' else ''
    return f'## 저장: {saved(status)}\n\n**되읽기: {read_back(check)}**{why}\n\n'


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--status', type=Path, required=True, help='the publisher status file')
    parser.add_argument('--stored-check', type=Path, required=True,
                        help='written by verify_lp_publication.py --stored --result')
    parser.add_argument('--summary', type=Path)
    args = parser.parse_args()
    check = load(args.stored_check)
    text = markdown(load(args.status), check)
    print(text)
    if args.summary:
        with args.summary.open('a', encoding='utf-8') as handle:
            handle.write(text + (check.get('kept_markdown') or ''))


if __name__ == '__main__':
    main()
