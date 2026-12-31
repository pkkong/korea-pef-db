"""List the official sources this run could not read, without failing the stored publication.

Every unread source keeps its previously stored programs (the collectors turn an error or
a missing artifact into a hold) and is reported here as '못 읽음' with its reason, both
as a workflow warning and in a small JSON file kept with the collection report. The run's
own result then means one thing only: whether this run's publication was stored and read
back. A source outage is never reported as 'no new notice'.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

LISTING_STAGES = ('institution_listing', 'institution_detail', 'institution_depth')
SHARED_STAGES = ('listing', 'detail', 'original_board')


def _load(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def outages(priority: Path, shared: Path, kfinco: Path, institution: Path, growth: Path | None = None) -> list[dict]:
    """[{source, reason}] for every source this run did not read completely."""
    found = []
    if growth is not None:
        # Growth finance stands alone since 12/31: its failure report keeps the stored data.
        growth_report = _load(growth)
        if growth_report is None:
            found.append({'source': 'kgrowth', 'reason': '성장금융 수집 파일 없음; 이전 자료 유지'})
        elif growth_report.get('error'):
            found.append({'source': 'kgrowth', 'reason': str(growth_report['error'])[:300]})
    report = _load(priority)
    if report is None:
        found.append({'source': 'priority', 'reason': '우체국·교직원공제회·수출입은행 수집 결과 파일 없음'})
    else:
        for key, value in sorted(report['sources'].items()):
            if value.get('error'):
                found.append({'source': key, 'reason': str(value['error'])[:300]})
    if not shared.exists():
        found.append({'source': 'shared', 'reason': '협회 게시판 수집 파일 없음; 이전 자료 유지'})
    if not kfinco.exists():
        found.append({'source': 'kfinco', 'reason': 'K-FINCO 원문 수집 파일 없음; 이전 자료 유지'})
    direct = _load(institution)
    if direct is None:
        found.append({'source': 'institution', 'reason': '기관 게시판 수집 파일 없음; 이전 자료 유지'})
    else:
        for hold in direct.get('holds', []):
            if hold.get('stage') in LISTING_STAGES:
                found.append({'source': hold.get('institution_id') or hold.get('channel') or 'institution',
                              'reason': f"{hold['stage']}: {str(hold.get('error') or hold.get('reason'))[:200]}"})
    shared_report = _load(shared)
    if shared_report is not None:
        for hold in shared_report.get('holds', []):
            stage = hold.get('stage')
            if stage in SHARED_STAGES or (stage in ('growth_search', 'kfinco_original')
                                          and hold.get('phase') in ('listing', 'detail')):
                found.append({'source': hold.get('source') or hold.get('institution_id') or 'shared',
                              'reason': f"{stage}: {str(hold.get('error') or hold.get('reason'))[:200]}"})
    unique = {(row['source'], row['reason']): row for row in found}
    return list(unique.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--priority', type=Path, required=True)
    parser.add_argument('--shared', type=Path, required=True)
    parser.add_argument('--kfinco', type=Path, required=True)
    parser.add_argument('--institution', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--summary', type=Path)
    parser.add_argument('--growth', type=Path)
    args = parser.parse_args()
    found = outages(args.priority, args.shared, args.kfinco, args.institution, args.growth)
    args.output.write_text(json.dumps({'unread': found}, ensure_ascii=False, indent=1))
    for row in found:
        print(f"::warning title=LP source not read (못 읽음)::{row['source']}: {row['reason']}")
    lines = ['', '### LP 못 읽은 출처 (이전 자료 유지)', '']
    lines += [f"- {row['source']}: {row['reason']}" for row in found] or ['- 없음']
    if args.summary:
        with args.summary.open('a') as handle:
            handle.write('\n'.join(lines) + '\n')
    print(f'Unread official sources: {len(found)}; their previous programs are kept')


if __name__ == '__main__':
    main()
