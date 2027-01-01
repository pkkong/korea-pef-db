"""A board whose checked notices fell sharply is '확인 필요한 줄어듦', not 정상 (2027-01-01).

On 2027-01-01 the KDB board went from 44 checked notices to 0 and the run said 정상. Each board
channel keeps a baseline in the stored institution_collection_coverage: the count it had when last
read properly and judged normal.

* The baseline only rises by itself. A drop is measured against it, so a slow slide
  (44 -> 30 -> 20) is caught as well as a sudden one.
* A drop: the count is half the baseline or less. With a baseline of 3 or less, only 0 counts.
* A day the listing could not be read keeps the baseline and any flag as they were.
* A flag clears when the board is read properly and the count is above the drop line again; the
  baseline stays, so a new drop turns it on again. Time alone never clears it.
* When a person confirms the drop is real, they lower the baseline in data/lp_board_shrink_reviews.json
  (channel, the count they checked, date, reason). A rolling window does lose old notices, and the
  summary tells those apart from notices that left the list.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

REVIEWS = Path(__file__).resolve().parents[3] / 'data' / 'lp_board_shrink_reviews.json'
SMALL = 3


def _count(value):
    return value if type(value) is int and value >= 0 else None


def load_reviews(path=REVIEWS):
    """{channel: review}; a missing file means none. A malformed file stops, like other review files."""
    if not path.exists():
        return {}
    reviews = {}
    for r in json.loads(path.read_text(encoding='utf-8')).get('reviews', []):
        if (not isinstance(r, dict) or set(r) != {'channel', 'candidate_count', 'reviewed_at', 'reason'}
                or not isinstance(r['channel'], str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', r['channel'])
                or _count(r['candidate_count']) is None
                or not isinstance(r['reviewed_at'], str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', r['reviewed_at'])
                or not isinstance(r['reason'], str) or not r['reason'].strip() or r['channel'] in reviews):
            raise ValueError('Invalid board shrink review')
        reviews[r['channel']] = r
    return reviews


def is_drop(baseline, now):
    if not baseline:
        return False
    return now == 0 if baseline <= SMALL else now * 2 <= baseline


def judge(previous, current, today, review=None):
    """Return the current coverage with 'shrink_baseline' and, for a drop, 'shrink' set."""
    current = copy.deepcopy(current)
    previous = previous or {}
    base = copy.deepcopy(previous.get('shrink_baseline'))
    # A stored 0 is no baseline: a board already read as empty would otherwise never be flagged (2027-01-01).
    if base is None and previous.get('listing_pages') and _count(previous.get('candidate_count')):
        base = {'candidate_count': previous['candidate_count'], 'older_rows_skipped': previous.get('older_rows_skipped', 0),
                'set_at': str(previous.get('checked_at') or '')[:10], 'source': 'read'}
    flag = copy.deepcopy(previous.get('shrink'))
    # A review on the day the baseline was set counts too (2027-01-01); one already applied is not reapplied.
    if review and (base is None or (review['reviewed_at'], review['candidate_count']) != (base.get('set_at'), base.get('candidate_count'))
                   and review['reviewed_at'] >= str(base.get('set_at') or '')):
        base = {'candidate_count': review['candidate_count'], 'older_rows_skipped': current.get('older_rows_skipped', 0),
                'set_at': review['reviewed_at'], 'source': 'review', 'reason': review['reason']}
        flag = None
    now = _count(current.get('candidate_count'))
    if not current.get('listing_pages') or now is None:
        # Not read: nothing new is known. Baseline and flag stay as they were.
        if base is not None:
            current['shrink_baseline'] = base
        if flag:
            current['shrink'] = flag
        return current
    if base is None:
        if not now:
            return current
        current['shrink_baseline'] = {'candidate_count': now, 'older_rows_skipped': current.get('older_rows_skipped', 0),
                                      'set_at': today, 'source': 'read'}
        return current
    if is_drop(base['candidate_count'], now):
        moved_out = max(0, current.get('older_rows_skipped', 0) - base.get('older_rows_skipped', 0))
        current['shrink'] = {'baseline': base['candidate_count'], 'candidate_count': now,
                             'since': (flag or {}).get('since') or today,
                             'moved_out_of_window': min(moved_out, base['candidate_count'] - now),
                             'left_the_list': max(0, base['candidate_count'] - now - moved_out)}
        current['shrink_baseline'] = base
        return current
    # Read properly and above the drop line again: the flag clears and the baseline stays, so a new drop
    # turns it on again (decided 2027-01-01). Time alone never clears it.
    if now > base['candidate_count']:
        base = {'candidate_count': now, 'older_rows_skipped': current.get('older_rows_skipped', 0),
                'set_at': today, 'source': 'read'}
    current['shrink_baseline'] = base
    return current


def judge_all(previous_coverage, coverage, today, reviews=None):
    """Judge every channel of this run's coverage against the stored coverage."""
    reviews = load_reviews() if reviews is None else reviews
    return {key: judge((previous_coverage or {}).get(key), c, today, reviews.get(key)) if isinstance(c, dict) else c
            for key, c in coverage.items()}


def summary_lines(coverage, names=None):
    """'산업은행(kdb): 기준 44 -> 0 (창 밖으로 나감 38, 목록에서 사라짐 6, 2027-01-01부터)' per flagged channel."""
    lines = []
    for key, c in sorted(coverage.items()):
        s = isinstance(c, dict) and c.get('shrink')
        if s:
            lines.append(f"{(names or {}).get(key, key)}: 기준 {s['baseline']} -> {s['candidate_count']} "
                         f"(창 밖으로 나감 {s['moved_out_of_window']}, 목록에서 사라짐 {s['left_the_list']}, {s['since']}부터)")
    return lines
