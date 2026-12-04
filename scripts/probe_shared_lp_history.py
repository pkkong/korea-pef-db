"""Walk association repost boards (KVCA, KOFIA) back to a fixed start date.

Read-only list rows only, through the shared collector's fetch and parser. Shows
whether reposts can backfill LPs whose own boards no longer keep old notices.
"""
import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/lp/src'))

import collect_shared_lp_notices as shared  # noqa: E402

RELEVANT = ('펀드', '출자', '블라인드', '운용사', '사모', 'PEF', 'PE')
# A PE-candidate title for the optional detail read. Bond/equity/real-estate
# mandates and hiring notices are not read; VC-only titles are kept as controls.
DETAIL_TITLE = ('블라인드', 'PE', '사모', '대체투자')
DETAIL_EXCLUDE = ('채권', '주식', '부동산', '채용', '인프라', '해외')


def detail_rows(rows, institutions, start, end, aliases):
    """Rows of the requested issuers inside the window whose title can be a PE call."""
    picked = []
    for row in rows:
        if not row['date'] or not start <= row['date'] <= end:
            continue
        if not any(w in row['title'] for w in DETAIL_TITLE) or any(w in row['title'] for w in DETAIL_EXCLUDE):
            continue
        institution, _ = shared.match_issuer(row['title'], row.get('issuer_name'), '', aliases)
        if institution in institutions:
            picked.append((institution, row))
    return picked


def read_details(picked, fetch, aliases, checked_at):
    """Read-only: the daily collector's own detail/attachment reader, no archive write."""
    notices, holds = [], []
    read_html = lambda url, kind: shared._complete_html(fetch(url, html_kind=kind), kind)
    attachment_fetch = lambda url, referer=None: fetch(url, referer)
    for institution, row in picked:
        try:
            notices.append(shared.collect_notice(row, row['channel'], row['listing_url'], institution, read_html,
                                                 attachment_fetch, aliases, checked_at, holds))
        except Exception as error:  # keep the reason; nothing is published from here
            holds.append({'stage': 'detail', 'url': row['url'], 'error': str(error)[:300]})
    return notices, holds


def walk(channel, base, start, max_pages, fetch):
    rows, stops, pending, done = [], 'page_limit', {1: base}, set()
    while pending and len(done) < max_pages:
        number = min(pending)
        url = pending.pop(number)
        done.add(number)
        try:
            html = shared._complete_html(fetch(url), 'listing')
            found, pages = shared.parse_listing(html, url, channel)
        except Exception as error:  # keep what was walked; the stop reason says why
            return rows, f'source_error: {error}'[:200], len(done)
        if not found:
            return rows, 'empty_page', len(done)
        rows.extend({**row, 'page': number, 'channel': channel, 'listing_url': url} for row in found)
        dated = [row['date'] for row in found if row['date']]
        if dated and max(dated) < start:
            return rows, 'reached_start', len(done)
        pending.update({p: u for p, u in pages.items() if p > number and p not in done})
        if not pending:
            stops = 'last_page'
    return rows, stops, len(done)


def direct_rows(rows, aliases):
    """Known repost rows (channel, url, title, date) from an earlier list walk."""
    picked = []
    for row in rows:
        channel = row['channel']
        if channel not in shared.CHANNELS:
            raise ValueError(f'unknown association channel: {channel}')
        parsed = shared.urlsplit(row['url'])
        if parsed.scheme != 'https' or parsed.netloc != shared.urlsplit(shared.CHANNELS[channel]).netloc:
            raise ValueError('detail row host mismatch')
        institution, _ = shared.match_issuer(row['title'], row.get('issuer_name'), '', aliases)
        if not institution:
            raise ValueError(f'detail row issuer not matched: {row["title"]}')
        picked.append((institution, {'source_id': shared.source_id(row['url'], channel), 'url': row['url'],
                                     'title': row['title'], 'date': row['date'], 'issuer_name': row.get('issuer_name'),
                                     'channel': channel, 'listing_url': shared.CHANNELS[channel]}))
    return picked


def direct_details(rows, out, budget):
    """Read-only detail/attachment reads of known rows; writes details.json and README.md."""
    from datetime import datetime, timezone
    out.mkdir(parents=True, exist_ok=True)
    aliases = shared.load_aliases()
    detail_fetch = lambda url, referer=None, html_kind=None: shared.fetch_bytes(url, referer, html_kind=html_kind,
                                                                                retry_budget=budget)
    notices, holds = read_details(direct_rows(rows, aliases), detail_fetch, aliases, datetime.now(timezone.utc).isoformat())
    (out / 'details.json').write_text(json.dumps({'notices': notices, 'holds': holds, 'transport': budget.events},
                                                 ensure_ascii=False, indent=2) + '\n')
    lines = ['# 협회 재게시 상세 직접 판독', '', '| 게시판 | 날짜 | 제목 | 범위 | 본문 지문 | 첨부 판독 |', '| --- | --- | --- | --- | --- | ---: |']
    for n in notices:
        lines.append(f"| {n['source_channel']} | {n['date']} | {n['title']} | {n['source_scope']} | {n['sha256'][:12]} | {len(n['attachment_texts'])} |")
    for h in holds:
        lines.append(f"| 보류 | {h.get('stage')} | {h.get('url')} | {str(h.get('error'))[:200]} | | |")
    regional = sum(1 for e in budget.events if e.get('runner_block_recovery'))
    lines += ['', f'서울 경로 사용 이벤트: {regional}']
    (out / 'coverage.json').write_text(json.dumps({'mode': 'direct_details', 'notices': len(notices), 'holds': len(holds)},
                                                  ensure_ascii=False, indent=2) + '\n')
    (out / 'README.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    return 0 if notices and not holds else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True)
    parser.add_argument('--max-pages', type=int, default=400)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--detail-institutions', default='', help='comma-separated institution ids to read details for')
    parser.add_argument('--detail-start', default='')
    parser.add_argument('--detail-end', default='')
    parser.add_argument('--detail-rows', type=Path, help='JSON list of known repost rows to read directly, no board walk')
    args = parser.parse_args()
    # One run-wide budget so an observed KOFIA runner block uses the reviewed
    # Seoul route (B-8b) exactly as the daily association collector does.
    budget = shared._FetchRetryBudget(shared.CHANNELS)
    fetch = lambda url: shared.fetch_bytes(url, html_kind='listing', retry_budget=budget)
    if args.detail_rows:
        return direct_details(json.loads(args.detail_rows.read_text()), args.out, budget)
    args.out.mkdir(parents=True, exist_ok=True)
    summary, lines = {}, [f'# 협회 재게시 게시판 과거 도달 범위 (시작 {args.start})', '',
                          '목록 행만 읽었습니다. 관련 제목 수는 PE 사업 수가 아닙니다.', '',
                          '| 게시판 | 읽은 쪽 | 가장 오래된 날짜 | 멈춘 이유 | 연도별 관련 제목 |', '| --- | ---: | --- | --- | --- |']
    with (args.out / 'rows.csv').open('w', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(['channel', 'date', 'issuer', 'title', 'url'])
        all_rows = []
        for channel, base in shared.CHANNELS.items():
            rows, stop, pages = walk(channel, base, args.start, args.max_pages, fetch)
            all_rows.extend(rows)
            kept = [r for r in rows if r['date'] and r['date'] >= args.start]
            relevant = [r for r in kept if any(w in r['title'] for w in RELEVANT)]
            years = Counter(r['date'][:4] for r in relevant)
            issuers = defaultdict(Counter)
            for r in relevant:
                issuers[r.get('issuer_name') or ''][r['date'][:4]] += 1
            oldest = min((r['date'] for r in rows if r['date']), default=None)
            summary[channel] = {'pages': pages, 'stop': stop, 'oldest_date': oldest, 'rows_since_start': len(kept),
                                'relevant_by_year': dict(sorted(years.items())),
                                'relevant_by_issuer': {k: dict(sorted(v.items())) for k, v in issuers.items() if k}}
            lines.append(f"| {channel} | {pages} | {oldest or '—'} | {stop} | " + ', '.join(f'{y}:{n}' for y, n in sorted(years.items())) + ' |')
            for r in kept:
                writer.writerow([channel, r['date'], r.get('issuer_name') or '', r['title'], r['url']])
    institutions = {i for i in args.detail_institutions.split(',') if i}
    if institutions:
        from datetime import datetime, timezone
        aliases = shared.load_aliases()
        picked = detail_rows(all_rows, institutions, args.detail_start or args.start, args.detail_end or '9999-12-31', aliases)
        detail_fetch = lambda url, referer=None, html_kind=None: shared.fetch_bytes(url, referer, html_kind=html_kind,
                                                                                    retry_budget=budget)
        notices, holds = read_details(picked, detail_fetch, aliases, datetime.now(timezone.utc).isoformat())
        (args.out / 'details.json').write_text(json.dumps({'notices': notices, 'holds': holds}, ensure_ascii=False, indent=2) + '\n')
        lines += ['', f'## 상세 판독 ({",".join(sorted(institutions))})', '', '| 게시판 | 날짜 | 제목 | 범위 | 첨부 판독 |', '| --- | --- | --- | --- | ---: |']
        for n in notices:
            lines.append(f"| {n['source_channel']} | {n['date']} | {n['title']} | {n['source_scope']} | {len(n['attachment_texts'])} |")
        for h in holds:
            lines.append(f"| 보류 | {h.get('stage')} | {h.get('url')} | {h.get('error')} | |")
    (args.out / 'coverage.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
    (args.out / 'README.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))


if __name__ == '__main__':
    raise SystemExit(main())
