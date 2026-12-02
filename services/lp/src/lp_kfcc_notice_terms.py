"""Read PE-only allocations from the issuer's structured, replayed notice body.

Eligibility binds to the PE section and its actual columns. A VC table can
contain a mistaken PE cell, and credit allocations are not equity PE evidence.
"""
import re
from urllib.parse import urlsplit


STAGES = {'1차심사': ('screening', '1차 심사'), '2차심사': ('interview', '2차 심사'),
          '현장실사': ('due_diligence', '실사'), '최종선정': ('selection', '최종 선정')}
PERIOD = r'(\d{1,2})월\s*(\d)주\s*[~～]\s*(?:(\d{1,2})월\s*)?(\d)주'


def _stage(notice, label, period_text, source_url):
    period = re.fullmatch(PERIOD, period_text.strip())
    if not period:
        return None
    month, week, end_month, end_week = map(int, (period[1], period[2], period[3] or period[1], period[4]))
    if not (1 <= month <= end_month <= 12 and 1 <= week <= 5 and 1 <= end_week <= 5) or (month == end_month and week > end_week):
        raise ValueError('invalid planned week range')
    key, title = STAGES[label]
    return {'stage': key, 'label': title, 'original_label': title,
            'date': f'{notice["date"][:4]}-{month:02}', 'end_date': f'{notice["date"][:4]}-{end_month:02}',
            'date_label': period_text.strip(), 'precision': 'month_range', 'status': 'planned', 'source_url': source_url}


def _offering_attachments(notice):
    """Retained, fingerprinted announcement attachments on the issuer host (no forms)."""
    host = urlsplit(notice['url']).hostname
    for url, text in (notice.get('attachment_texts') or {}).items():
        name = next((a.get('name', '') for a in notice.get('attachments', []) if isinstance(a, dict) and a.get('url') == url), '')
        if (urlsplit(url).hostname == host and re.fullmatch('[0-9a-f]{64}', (notice.get('attachment_hashes') or {}).get(url, ''))
                and not re.search('양식|서식|서약서', name) and isinstance(text, str)):
            yield url, text


def _equity_2024(notice):
    """2024 layout: one `선정 개요` table with domestic Credit and Equity strategies.

    Only the Equity row is PE. The board body says `첨부 파일을 참조`, so the
    blind, institutional-PEF and public-competition terms and the same Equity
    row must also appear in the retained announcement attachment.
    """
    body = notice['body']
    start = re.search(r'(?m)^\d+\.\s*선정\s*개요\s*$', body)
    if not start:
        return None
    end = re.search(r'(?m)^\d+\.\s*\S', body[start.end():])
    section = body[start.end():start.end() + end.start()] if end else ''
    header = ['구분', '구분', '전략', '세부전략', '선정수', '총위탁금액', '펀드별최소결성규모']
    rows, reading = [], False
    for line in section.splitlines():
        cells = [c.strip() for c in line.split('\t')]
        if [re.sub(r'\s+', '', c) for c in cells] == header:
            if reading:
                raise ValueError('ambiguous allocation table')
            reading = True
            continue
        if not reading or not line.strip():
            continue
        if len(cells) != 7 or re.sub(r'\s+', '', cells[0]) != '국내' or cells[1] not in ('Credit', 'Equity'):
            return None
        rows.append(cells)
    equity = [cells for cells in rows if cells[1] == 'Equity']
    if len(equity) != 1:
        return None
    cells = equity[0]
    # The board body spells the strategy `Buyouy, Growth`; the attachment says `Buyout, Growth`.
    if not re.fullmatch(r'Buyou[ty]\s*[,·]\s*Growth', cells[2], re.I):
        return None
    count = re.fullmatch(r'(\d+)개사', cells[4])
    amount = re.fullmatch(r'([\d,]+)억원\s*이하', cells[5])
    minimum = re.fullmatch(r'([\d,]+)억원\s*이상', cells[6])
    if not count or not amount or not minimum:
        raise ValueError('Equity allocation columns not independently readable')
    n, total, fund_min = int(count[1]), int(amount[1].replace(',', '')), int(minimum[1].replace(',', ''))
    if not 0 < n or not 0 < total < fund_min * n:
        raise ValueError('Equity allocation does not reconcile with the minimum fund size')
    confirmed = []
    for url, text in _offering_attachments(notice):
        compact = re.sub(r'\s+', '', text)
        row = 'EquityBuyout,Growth' in compact and f'{n}개사{amount[1]}억원이하{minimum[1]}억원이상' in compact
        if (row and all(token in compact for token in ('위탁펀드형대체투자(블라인드형)', '기관전용사모집합투자기구', '공개모집'))
                and '창업·벤처전문사모집합투자기구는제외' in compact):
            confirmed.append((url, text))
    if len(confirmed) != 1:
        return None
    url, text = confirmed[0]
    sha = notice['attachment_hashes'][url]
    planned, lines = [], [line.strip() for line in text.splitlines()]
    for index, line in enumerate(lines[:-1]):
        label = re.sub(r'[①②③④⑤\s]', '', line)
        if label in STAGES:
            stage = _stage(notice, label, lines[index + 1], url)
            if stage:
                planned.append(stage)
    total_krw = total * 100_000_000
    segment = {'name': 'Buyout, Growth', 'amount_krw': total_krw, 'manager_count': n}
    return {'planned_schedule': planned, 'commitment_amount_krw': total_krw, 'commitment_label': f'{total:,}억원 이내',
            'manager_count': n, 'manager_count_label': f'{n}개사', 'amount_scope': 'pe_only',
            'fund_target_label': f'최소 {fund_min:,}억원 (펀드별)', 'segments': [segment],
            'primary_investment': {'text': cells[3], 'items': ['Buyout, Growth: ' + cells[3]], 'source_url': notice['url']},
            'extraction_evidence': {'pe_allocation': [
                {'source_url': notice['url'], 'sha256': notice['sha256'], 'quote': '\t'.join(cells)},
                {'source_url': url, 'sha256': sha, 'quote': f'Equity Buyout, Growth … {n}개사 {amount[1]}억원 이하 {minimum[1]}억원 이상'}]}}


def allocation(notice):
    if notice.get('institution_id') != 'kfcc':
        return None
    body = notice['body']
    start = re.search(r'(?m)^\d+\.\s*PE\s*부문\s*선정\s*개요\s*$', body)
    if not start:
        return _equity_2024(notice)
    end = re.search(r'(?m)^\d+\.\s*VC\s*부문\s*선정\s*개요\s*$', body[start.end():])
    if not end:
        return None
    section = body[start.end():start.end()+end.start()]
    compact = re.sub(r'\s+', '', section)
    if not all(token in compact for token in ('블라인드형', '기관전용사모집합투자기구', '공개모집')):
        return None
    header = ['구분', '구분', '전략', '세부전략', '선정수', '총위탁금액', '운용사별위탁금액']
    rows, reading = [], False
    for line in section.splitlines():
        cells = [c.strip() for c in line.split('\t')]
        if [re.sub(r'\s+', '', c) for c in cells] == header:
            if reading:
                raise ValueError('ambiguous PE allocation table')
            reading = True
            continue
        if not reading:
            continue
        if len(cells) != 7:
            break
        if re.sub(r'\s+', '', cells[0]) != '국내' or cells[1] != 'PE':
            return None
        if not re.fullmatch(r'Special\s+Situation|Buyout\s*[,·]\s*Growth', cells[2], re.I):
            return None
        count = re.fullmatch(r'(\d+)개사', cells[4])
        amount = re.fullmatch(r'([\d,]+)억원', cells[5])
        per = re.fullmatch(r'([\d,]+)[~～]([\d,]+)억원', cells[6])
        if not count or not amount or not per:
            raise ValueError('PE allocation columns not independently readable')
        n, total = int(count[1]), int(amount[1].replace(',', ''))
        low, high = [int(value.replace(',', '')) for value in per.groups()]
        if not 0 < low <= high or not n*low <= total <= n*high:
            raise ValueError('PE allocation outside per-manager range')
        rows.append({'name': cells[2], 'amount_krw': total*100_000_000, 'manager_count': n,
                     'per_fund_min_krw': low*100_000_000, 'per_fund_max_krw': high*100_000_000,
                     'purpose': cells[3], 'quote': line})
    if not rows or len({r['name'] for r in rows}) != len(rows):
        return None
    total = sum(r['amount_krw'] for r in rows)
    count = sum(r['manager_count'] for r in rows)
    evidence = [{'source_url': notice['url'], 'sha256': notice['sha256'], 'quote': row['quote']} for row in rows]
    planned = []
    for line in body.splitlines():
        cells = line.split('\t')
        if len(cells) != 3:
            continue
        label = re.sub(r'[①②③④⑤\s]', '', cells[0])
        if label not in STAGES:
            continue
        stage = _stage(notice, label, cells[1], notice['url'])
        if stage:
            planned.append(stage)
    return {'planned_schedule': planned, 'commitment_amount_krw': total, 'commitment_label': f'{total/100_000_000:,.0f}억원',
            'manager_count': count, 'manager_count_label': f'{count}개사', 'amount_scope': 'pe_only',
            'segments': [{k: v for k, v in row.items() if k not in {'purpose', 'quote'}} for row in rows],
            'primary_investment': {'text': '; '.join(row['purpose'] for row in rows),
                'items': [row['name'] + ': ' + row['purpose'] for row in rows], 'source_url': notice['url']},
            'extraction_evidence': {'pe_allocation': evidence}}
