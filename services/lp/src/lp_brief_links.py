"""LP <-> Brief links (E-3).

Brief decides which article is about which LP institution and which official
program stage (services/newsletter/src/newsletter_entity_tags.py). LP never
re-guesses: it reads the published Brief archive and lists, on each
institution and program page, the articles whose stored links point to it.

Also builds the program rows LP adds to its public context so Brief can
match an article to one official program stage.
"""
from __future__ import annotations

import json
import os
import re
from html import escape
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

DEFAULT_ARCHIVE_URL = 'https://pkkong.github.io/kpef-newsletter/archive.json'
CONTEXT_VERSION = 'lp-brief-context-v1'
MAX_ARTICLES = 6
_ID = re.compile(r'[a-z0-9_-]+')
_DATE = re.compile(r'\d{4}-\d{2}-\d{2}')
_YEAR = re.compile(r'(20\d{2})\s*년')

STAGE_RECRUITMENT = 'recruitment'
STAGE_SHORTLIST = 'shortlist'
STAGE_SELECTION = 'selection'


def h(value):
    return escape(str(value if value is not None else ''), quote=True)


def event_stage(event_type):
    """Stage family of an official program event, shared with Brief by value."""
    text = re.sub(r'\s+', '', str(event_type or ''))
    if not text:
        return ''
    if any(word in text for word in ('1차', '접수결과', '우선협상', '숏리스트', '서류', '중간', '실사')):
        return STAGE_SHORTLIST
    if '선정' in text or '결과' in text:
        return STAGE_SELECTION
    if any(word in text for word in ('공고', '모집', '접수')):
        return STAGE_RECRUITMENT
    return ''


def program_rows(programs, lp_url):
    """Every published program with its official stage dates (LP -> Brief)."""
    rows = []
    for p in programs:
        stages = []
        for e in p['events']:
            stage = event_stage(e.get('type'))
            if stage and _DATE.fullmatch(str(e.get('date') or '')[:10]):
                stages.append({'stage': stage, 'date': str(e['date'])[:10], 'type': e['type']})
        if not stages:
            continue
        title = p.get('public_title') or p['title']
        match = _YEAR.search(title) or _YEAR.search(str(p.get('list_title') or ''))
        scope = '크레딧' if p.get('credit_scope') else 'PE·VC' if p.get('mixed_scope') else 'PE'
        rows.append({
            'id': p['id'],
            'lpCode': p['institution_id'],
            'lpName': p['institution_name'],
            'title': title,
            'programName': p.get('list_title') or title,
            'year': match.group(1) if match else min(s['date'] for s in stages)[:4],
            'url': f'{lp_url}/program-{p["id"]}.html',
            'assetScope': scope,
            'stages': stages,
            'selectedGpNames': list(dict.fromkeys(g['name'] for g in p.get('selected_gps') or [])),
        })
    rows.sort(key=lambda r: r['id'])
    return rows


def _lp_target(url, lp_hosts, prefix):
    parts = urlsplit(str(url or ''))
    if parts.scheme != 'https' or parts.netloc not in lp_hosts:
        return ''
    match = re.fullmatch(rf'/{prefix}-([a-z0-9_-]+)\.html', parts.path)
    return match.group(1) if match else ''


def context_from_archive(archive, *, newsletter_url=None, lp_url=None, read_at=''):
    """Index the Brief archive by the LP pages its stored links point to."""
    newsletter_url = (newsletter_url or os.environ.get('NEWSLETTER_PUBLIC_URL')
                      or 'https://kpef-newsletter.vercel.app').rstrip('/')
    lp_url = (lp_url or os.environ.get('LP_PUBLIC_URL') or 'https://kpef-lp.vercel.app').rstrip('/')
    lp_hosts = {urlsplit(lp_url).netloc, 'kpef-lp.vercel.app'}
    programs, institutions = {}, {}

    def add(index, key, row):
        rows = index.setdefault(key, [])
        if all(r['url'] != row['url'] for r in rows):
            rows.append(row)

    for issue in archive if isinstance(archive, list) else []:
        if not isinstance(issue, dict):
            continue
        day = str(issue.get('reportDate') or '')[:10]
        if not _DATE.fullmatch(day):
            continue
        for article in issue.get('articles') or []:
            if not isinstance(article, dict):
                continue
            url = str(article.get('url') or '').strip()
            title = ' '.join(str(article.get('title') or '').split())
            if not url.startswith('https://') or not title:
                continue
            base = {'date': day, 'title': title, 'source': ' '.join(str(article.get('source') or '').split()),
                    'url': url, 'briefUrl': f'{newsletter_url}/?date={day}'}
            for link in article.get('programLinks') or []:
                if not isinstance(link, dict):
                    continue
                program_id = _lp_target(link.get('url'), lp_hosts, 'program')
                if program_id and program_id == str(link.get('id') or ''):
                    add(programs, program_id, {**base, 'stage': ' '.join(str(link.get('stage') or '').split())})
            for link in article.get('lpProfileLinks') or []:
                if not isinstance(link, dict):
                    continue
                code = _lp_target(link.get('url'), lp_hosts, 'institution')
                if code and code == str(link.get('code') or ''):
                    add(institutions, code, base)
    order = lambda rows: sorted(rows, key=lambda r: (r['date'], r['url']), reverse=True)[:MAX_ARTICLES]
    return {
        'schemaVersion': CONTEXT_VERSION,
        'readAt': read_at,
        'programs': {k: order(v) for k, v in sorted(programs.items())},
        'institutions': {k: order(v) for k, v in sorted(institutions.items())},
    }


def fetch_archive(url=None, timeout=30):
    request = Request(url or os.environ.get('NEWSLETTER_ARCHIVE_URL') or DEFAULT_ARCHIVE_URL,
                      headers={'User-Agent': 'kpef-lp-brief-links/1.0'})
    with urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode('utf-8'))
    if not isinstance(payload, list) or not any(isinstance(i, dict) and i.get('articles') for i in payload):
        raise ValueError('Published Brief archive has no articles')
    return payload


def valid_context(value):
    return (isinstance(value, dict) and value.get('schemaVersion') == CONTEXT_VERSION
            and isinstance(value.get('programs'), dict) and isinstance(value.get('institutions'), dict))


def related_briefs_html(rows, note):
    """`관련 브리프` section: article, publisher, stage, and the Brief issue it ran in."""
    if not rows:
        return ''
    items = ''
    for r in rows:
        meta = ' · '.join(x for x in (r.get('source'), r.get('stage')) if x)
        items += (f'<li class="event"><time>{h(r["date"])}</time><div>'
                  f'<strong><a href="{h(r["url"])}" target="_blank" rel="noreferrer">{h(r["title"])}</a></strong>'
                  f'<small>{h(meta)}{" · " if meta else ""}<a href="{h(r["briefUrl"])}">브리프 {h(r["date"][5:].replace("-", "."))}</a></small>'
                  '</div></li>')
    return (f'<section id="briefs"><h2>관련 브리프</h2><ol class="event-list">{items}</ol>'
            f'<p class="muted">{h(note)}</p></section>')
