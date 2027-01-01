#!/usr/bin/env python3
"""Read the public LP pages before and after report maintenance and say whether they stayed the same.

  before --out FILE                     read the pages and keep what was there; never stops the job
  after --before FILE --out FILE ...    read them again, compare, write the run summary

The public site is a set of fixed files that a person uploads. It carries a list of its own files
(site-files.json), which changes with every upload; that is how a new upload is told apart from a page
that changed for no reason. The check only reads the public site. The institutions' original links are
compared as text and never opened. Nothing here says that newly collected data reached the site.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import html
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

BASE = 'https://theplaybook-kr.pages.dev'
MANIFEST = 'site-files.json'
FIRST = 'lp/index.html'
PAGE = re.compile(r'lp/(?:index|(?:institution|program|selected-gp)-[A-Za-z0-9_-]+)\.html')
PROGRAM = re.compile(r'lp/program-[A-Za-z0-9_-]+\.html')
INSTITUTION = re.compile(r'lp/institution-[A-Za-z0-9_-]+\.html')
SCRIPT = re.compile(r'<script\b.*?</script>', re.S | re.I)
LINK = re.compile(r'\s(?:href|src)="([^"]*)"')
GONE = (404, 410)
MAX_BYTES = 25 * 1024 * 1024
MANY_UNREAD = 10
REST = 20  # seconds before the addresses that gave no answer are asked once more

PASS, FAIL, UNKNOWN = '통과', '실패', '확인 못 함'


class Unread(Exception):
    """The site gave no usable answer, so nothing can be said about it."""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def request(url, method='GET', tries=3, pause=2):
    """(status, body). 404/410 is an answer; any other refusal, error or silence is Unread."""
    for attempt in range(tries):
        try:
            with urlopen(Request(url, method=method, headers={'User-Agent': 'site-check/1', 'Cache-Control': 'no-cache'}), timeout=30) as reply:
                if urlsplit(reply.geturl()).netloc != urlsplit(url).netloc:
                    raise Unread('다른 주소가 대신 답함')
                return reply.status, reply.read(MAX_BYTES)
        except HTTPError as error:
            if error.code in GONE:
                return error.code, b''
            why, again = f'HTTP {error.code}', error.code >= 500 or error.code == 429
        except (OSError, ValueError) as error:  # URLError, timeouts and broken connections are OSError
            why, again = type(error).__name__, True
        if not again or attempt == tries - 1:
            raise Unread(why)
        time.sleep(pause * 2 ** attempt)


def address(base, name):
    """Pages are served without index.html or .html."""
    if name == 'index.html' or name.endswith('/index.html'):
        name = name[:-len('index.html')]
    elif name.endswith('.html'):
        name = name[:-len('.html')]
    return f'{base.rstrip("/")}/{quote(name)}'


def read_list(base, get):
    status, raw = get(f'{base}/{MANIFEST}?t={time.time_ns()}')
    if status != 200:
        raise Unread(f'파일 목록 HTTP {status}')
    try:
        files = json.loads(raw)
        good = all(re.fullmatch(r'[0-9a-f]{64}', digest) for digest in files.values())
    except (ValueError, TypeError, AttributeError):
        good = False
    if not good or FIRST not in files:
        raise Unread('파일 목록을 읽을 수 없음')
    return sha(raw), files


def links(name, page, files, base):
    """(files or paths of this site, addresses of other sites) that a page points at."""
    host, inside, outside = urlsplit(base).netloc, set(), set()
    for raw in LINK.findall(SCRIPT.sub('', page)):
        raw = html.unescape(raw).strip()
        link = urlsplit(raw)
        if link.netloc and link.netloc != host:
            outside.add(raw)
        elif link.scheme in ('', 'http', 'https') and link.path:
            path = unquote(urljoin('/' + name, link.path)).lstrip('/')
            known = [n for n in (path, path + 'index.html', path + '.html', path + '/index.html') if n in files]
            inside.add(known[0] if known else path)
    return sorted(inside), sorted(outside)


def snapshot(base=BASE, get=request, tries=3):
    """What the public LP pages are now. A site that switches while it is read is read again."""
    base = base.rstrip('/')
    try:
        for _ in range(tries):
            release, files = read_list(base, get)
            found = read_pages(base, files, get)
            if read_list(base, get)[0] == release:
                return {'release': release, **found}
        raise Unread('읽는 동안 공개본이 계속 바뀜')
    except Unread as error:
        return {'error': str(error)}


def read_pages(base, files, get):
    names = sorted(name for name in files if PAGE.fullmatch(name))
    unread, late = {}, []

    def one(name, method='GET'):
        if len(unread) >= MANY_UNREAD:
            return None
        try:
            return get(address(base, name), method)
        except Unread as error:
            unread[name] = str(error)
            return None

    def each(wanted, method='GET'):
        """Ask for every address; the few that gave no answer once more after a rest (2027-01-01: one
        slow address made the whole comparison worthless). Many silent ones are a fault of the site."""
        answers = dict(zip(wanted, pool.map(lambda name: one(name, method), wanted)))
        silent = [name for name in wanted if name in unread]
        if silent and len(unread) < MANY_UNREAD:
            time.sleep(REST)
            for name in silent:
                del unread[name]
            answers.update(zip(silent, pool.map(lambda name: one(name, method), silent)))
            late.extend(name for name in silent if name not in unread)
        return answers

    with ThreadPoolExecutor(6) as pool:
        replies = each(names)
        if len(unread) >= MANY_UNREAD:
            raise Unread(f'여러 화면이 답하지 않음 ({next(iter(unread.values()))})')
        gone = [name for name, reply in replies.items() if reply and reply[0] != 200]
        pages, targets = {}, {}
        for name, reply in replies.items():
            if reply and reply[0] == 200:
                inside, outside = links(name, reply[1].decode('utf-8', 'replace'), files, base)
                pages[name] = {'sha256': sha(reply[1]), 'as_listed': sha(reply[1]) == files[name], 'originals': outside}
                if name == FIRST:
                    shown = [n for n in inside if PROGRAM.fullmatch(n)]
                for target in inside:
                    targets.setdefault(target, name)
        others = sorted(set(targets) - set(names))
        answers = each(others, 'HEAD')
        if len(unread) >= MANY_UNREAD:
            raise Unread(f'여러 안쪽 링크가 답하지 않음 ({next(iter(unread.values()))})')
    broken = {name: targets[name] for name in targets
              if name in gone or (answers.get(name) and answers[name][0] != 200)}
    return {'pages': pages, 'gone': gone, 'broken': broken, 'unread': unread, 'late': sorted(late),
            'programs': shown if FIRST in pages else [], 'inner_links': len(targets)}


def empty(read):
    """Why a reading cannot be compared, or None."""
    if not read or 'error' in read:
        return (read or {}).get('error') or '읽은 기록이 없음'
    if not read['programs']:
        return '첫 화면의 사업 목록이 비어 있음' if FIRST in read['pages'] else '첫 화면을 읽지 못함'
    for kind, form in (('사업', PROGRAM), ('기관', INSTITUTION)):
        if not any(form.fullmatch(name) for name in read['pages']):
            return f'{kind} 화면이 하나도 없음'
    return None


def some(names):
    names = [name.removeprefix('lp/').removesuffix('.html') for name in sorted(names)]
    return ', '.join(names[:5]) + (f' 외 {len(names) - 5}개' if len(names) > 5 else '')


def compare(before, after):
    """{'result', 'republished', 'lines'}: a confirmed fault wins over 'could not tell'."""
    faults, unsure, notes = [], [], []
    for when, read in (('보관 전', before), ('보관 후', after)):
        why = empty(read)
        if why:
            unsure.append(f'{when} 화면을 견줄 만큼 읽지 못함: {why}')
        elif read['unread']:
            unsure.append(f'{when} 읽지 못한 주소 {len(read["unread"])}개: {some(read["unread"])} ({next(iter(read["unread"].values()))})')
        elif read.get('late'):
            notes.append(f'{when} 한 번 쉬고 다시 물어 읽은 주소 {len(read["late"])}개: {some(read["late"])}')
    has_after = after and 'error' not in after
    if has_after:
        if after['gone']:
            faults.append(f'파일 목록에는 있으나 열리지 않는 화면 {len(after["gone"])}개: {some(after["gone"])}')
        if after['broken']:
            target, page = sorted(after['broken'].items())[0]
            faults.append(f'끊긴 안쪽 링크 {len(after["broken"])}개: {some(after["broken"])} (예: {some([page])} 화면에서 {target})')
        odd = [name for name, page in after['pages'].items() if not page['as_listed']]
        if odd:
            faults.append(f'공개본의 파일 목록과 내용이 다른 화면 {len(odd)}개: {some(odd)}')
    republished = False
    # A half-read site is still compared for the pages both readings hold; an empty one is not.
    if not empty(before) and not empty(after):
        republished = before['release'] != after['release']
        old, new = before['pages'], after['pages']
        lost = set(old) - set(new) - set(after['gone']) - set(after['unread'])
        if lost:
            # Withdrawn programs keep their address, so a new upload must not lose one either.
            faults.append(f'사라진 화면 {len(lost)}개: {some(lost)}')
        changed = [name for name in old.keys() & new.keys() if old[name]['sha256'] != new[name]['sha256']]
        moved = [name for name in changed if old[name]['originals'] != new[name]['originals']]
        dropped = set(before['programs']) - set(after['programs'])
        said = f'내용이 바뀐 화면 {len(changed)}개: {some(changed)}' if changed else ''
        if moved:
            said += f'. 그중 원문 링크가 바뀐 화면 {len(moved)}개: {some(moved)}'
        if republished:
            added = set(new) - set(old)
            notes.append('새로 공개됨: 보관 작업 사이에 새 판이 올라옴. ' + (said or 'LP 화면 내용은 그대로'))
            if added:
                notes.append(f'새 판에 더해진 화면 {len(added)}개: {some(added)}')
            if dropped:
                notes.append(f'새 판의 첫 화면 목록에서 빠진 사업 {len(dropped)}건: {some(dropped)} (내린 사업인지 사람이 확인)')
        elif changed:
            faults.append(said)
    if has_after and not empty(after):
        notes.append(f'읽은 LP 화면 {len(after["pages"])}개, 첫 화면의 사업 {len(after["programs"])}건, 안쪽 링크 {after["inner_links"]}개')
    result = FAIL if faults else UNKNOWN if unsure else PASS
    return {'result': result, 'republished': republished, 'lines': faults + unsure + notes}


WORK = {'archive': '보관', 'inspect': '점검', 'verify': '보관본 확인', 'restore': '복원', 'reclaim': '공간 회수'}


def maintenance(outcome, mode, report):
    """(line for the archive step, line for the stored data, this run cannot be called good)."""
    if outcome == 'skipped':
        return ('보관: 하지 않음 (앞 단계가 실패해 시작하지 않음)',
                '저장본 보존: 해당 없음 (이 작업은 저장본을 건드리지 않음)', False)
    good = outcome == 'success' and (report or {}).get('status') == 'ok'
    stage = (report or {}).get('stage')
    where = '' if good else f' ({stage} 단계에서 멈춤)' if stage else ' (결과를 남기지 못하고 멈춤)'
    if mode == 'archive':
        first = f'보관: {"성공" if good else "실패"}{where}'
        if good:
            first += f' (이번에 옮긴 보고서 {sum(r.get("status") == "archived" for r in report["results"])}건)'
    else:
        first = f'보관: 하지 않음. {WORK.get(mode, mode)} 작업 {"성공" if good else "실패"}{where}'
    if not good:
        why = '끝났지만 결과 기록을 읽을 수 없음' if report is None else '끝났지만 결과 기록에 성공이라고 적혀 있지 않음'
        if outcome == 'success':  # it ended well but its result cannot be read: neither a success nor a failure
            first = f'보관: {"" if mode == "archive" else f"하지 않음. {WORK.get(mode, mode)} 작업 "}확인 못 함 ({why})'
            return first, '저장본 보존: 확인 못 함 (결과 기록이 온전하지 않아 앞뒤를 견줄 수 없음)', True
        return first, '저장본 보존: 확인 못 함 (작업이 끝나지 않아 앞뒤를 견줄 수 없음)', False
    if 'before' not in report:
        return first, '저장본 보존: 해당 없음 (읽기만 하는 작업)', False
    before, after = report['before'], (report.get('reuse_space') or {}).get('after') or report['after']
    lost = {row['run_id'] for row in before['rows']} - {row['run_id'] for row in after['rows']}
    if lost:
        return first, f'저장본 보존: 실패 (수집 이력 {len(lost)}건이 없어짐)', True
    if before['published'] != after['published'] or before['reviews'] != after['reviews']:
        return first, f'저장본 보존: 수집 이력 {len(before["rows"])}건 유지. 작업 사이에 새 저장이나 검토가 있어 현재 저장본은 앞뒤가 다름', False
    return first, f'저장본 보존: 확인됨 (수집 이력 {len(before["rows"])}건, 현재 저장본과 검토 기록이 그대로)', False


def summary(first, stored, check):
    lines = ['### LP 저장 공간 정리', '', f'- {first}', f'- {stored}',
             f'- 공개 화면 검사: {check["result"]}' + (' (새로 공개됨)' if check['republished'] else '')]
    lines += [f'  - {line}' for line in check['lines']]
    lines += ['', '공개 화면 검사는 이 작업 앞뒤로 지금 공개된 LP 화면이 온전한지만 봅니다. '
              '새로 수집한 자료가 공개 사이트에 반영됐다는 뜻이 아닙니다.']
    return '\n'.join(lines) + '\n'


def load(path):
    try:
        found = json.loads(Path(path).read_text(encoding='utf-8'))
        return found if isinstance(found, dict) else None
    except (OSError, ValueError):
        return None


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')


def main(argv=None, get=request):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('when', choices=['before', 'after'])
    parser.add_argument('--base', default=BASE)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--before', type=Path)
    parser.add_argument('--maintenance', type=Path, help='result.json of the maintenance step')
    parser.add_argument('--outcome', default='', help='outcome of the maintenance step')
    parser.add_argument('--mode', default='inspect')
    args = parser.parse_args(argv)
    now = snapshot(args.base, get)
    if args.when == 'before':
        save(args.out, now)
        print(f'보관 전 공개 화면: {empty(now) or str(len(now["pages"])) + "개 읽음"}')
        return 0
    check = compare(load(args.before) if args.before else None, now)
    save(args.out, {**check, 'after': now})
    first, stored, wrong = maintenance(args.outcome, args.mode, load(args.maintenance) if args.maintenance else None)
    text = summary(first, stored, check)
    print(text)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as out:
            out.write(text)
    return 1 if wrong or check['result'] != PASS else 0


if __name__ == '__main__':
    raise SystemExit(main())
