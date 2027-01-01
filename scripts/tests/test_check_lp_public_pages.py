"""The public LP page check, against a small made-up site. Nothing here opens a network connection."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import check_lp_public_pages as check  # noqa: E402

BASE = 'https://site.example'


def site(**changes):
    files = {
        'index.html': '<a href="/lp/">출자사업</a>',
        'lp/index.html': '<a href="program-a-1.html">가</a><a href="program-b-1.html#selection">나</a>'
                         '<a href="institution-a.html">기관</a><img src="marks/a.png"><script>x=`<a href="${y}">`</script>',
        'lp/institution-a.html': '<a href="index.html">목록</a><a href="program-a-1.html">가</a>',
        'lp/program-a-1.html': '<a href="https://fund.example/1?a=1&amp;b=2">원문</a><a href="/gp/gp-1.html">운용사</a>',
        'lp/program-b-1.html': '<a href="https://fund.example/2">원문</a><p>300억원</p>',
        'lp/program-old-1.html': '<p>내린 사업</p>',
        'lp/marks/a.png': 'png',
        'gp/gp-1.html': '<p>운용사</p>',
    }
    files.update(changes.pop('files', {}))
    return {name: body for name, body in files.items() if body is not None}


class Site:
    """Answers like the host: by address without .html, with the list of the files it was given."""

    def __init__(self, files, listed=None, status=None):
        self.files, self.status, self.asked = files, status or {}, []
        names = files if listed is None else listed
        self.list = json.dumps({n: hashlib.sha256(b.encode()).hexdigest() for n, b in names.items()}).encode()

    def __call__(self, url, method='GET'):
        assert url.startswith(BASE + '/'), url
        path = url[len(BASE) + 1:].split('?')[0]
        self.asked.append((method, path))
        code = self.status.get(path, self.status.get('*'))
        if code in check.GONE:
            return code, b''
        if code:
            raise check.Unread(f'HTTP {code}')
        if path == check.MANIFEST:
            return 200, self.list
        for name in (path, path + 'index.html', path + '.html'):
            if name in self.files:
                return 200, self.files[name].encode()
        return 404, b''


def setUpModule():
    rest = mock.patch.object(check, 'REST', 0)
    rest.start()
    unittest.addModuleCleanup(rest.stop)


def read(files=None, **more):
    return check.snapshot(BASE, Site(site() if files is None else files, **more))


class Slow(Site):
    """Some addresses give no answer the first `times` times."""

    def __init__(self, names, times=1):
        super().__init__(site())
        self.left = dict.fromkeys(names, times)

    def __call__(self, url, method='GET'):
        path = url[len(BASE) + 1:].split('?')[0]
        if self.left.get(path):
            self.left[path] -= 1
            self.asked.append((method, path))
            raise check.Unread('TimeoutError')
        return super().__call__(url, method)


class CompareTests(unittest.TestCase):
    def verdict(self, after, before=None):
        return check.compare(read() if before is None else before, after)

    def assertSaid(self, found, result, *words):
        self.assertEqual(found['result'], result, found)
        for word in words:
            self.assertIn(word, '\n'.join(found['lines']))

    def test_same_pages_pass(self):
        found = self.verdict(read())
        self.assertSaid(found, '통과', '첫 화면의 사업 2건')
        self.assertFalse(found['republished'])

    def test_only_the_public_site_is_asked(self):
        asked = Site(site())
        before = check.snapshot(BASE, asked)
        self.assertEqual(before['pages']['lp/program-a-1.html']['originals'], ['https://fund.example/1?a=1&b=2'])
        self.assertIn(('HEAD', 'gp/gp-1'), asked.asked)

    def test_a_listed_page_that_does_not_open_fails(self):
        self.assertSaid(self.verdict(read(status={'lp/program-old-1': 404})), '실패', '열리지 않는 화면 1개: program-old-1')

    def test_a_page_gone_from_the_site_and_its_list_fails_even_in_a_new_upload(self):
        found = self.verdict(read(site(files={'lp/program-old-1.html': None})))
        self.assertSaid(found, '실패', '사라진 화면 1개: program-old-1', '새로 공개됨')

    def test_changed_content_without_a_new_upload_fails(self):
        changed = site(files={'lp/program-b-1.html': '<a href="https://fund.example/9">원문</a><p>200억원</p>'})
        found = self.verdict(read(changed, listed=site()))
        self.assertSaid(found, '실패', '내용이 바뀐 화면 1개: program-b-1', '원문 링크가 바뀐 화면 1개', '파일 목록과 내용이 다른 화면 1개')

    def test_a_wrong_page_that_was_already_there_still_fails(self):
        wrong = read(site(files={'lp/program-b-1.html': 'x'}), listed=site())
        self.assertSaid(self.verdict(wrong, wrong), '실패', '파일 목록과 내용이 다른 화면')

    def test_a_broken_inner_link_fails(self):
        found = self.verdict(read(status={'gp/gp-1': 404}))
        self.assertSaid(found, '실패', '끊긴 안쪽 링크 1개', 'program-a-1 화면에서 gp/gp-1.html')

    def test_a_refusal_is_not_a_pass_and_not_a_fault(self):
        for status in ({'*': 402}, {check.MANIFEST: 402}, {'lp/program-a-1': 402}, {'gp/gp-1': 503}):
            with self.subTest(status=status):
                self.assertSaid(self.verdict(read(status=status)), '확인 못 함', '보관 후')
                self.assertSaid(self.verdict(read(), read(status=status)), '확인 못 함', '보관 전')

    def test_an_address_that_gave_no_answer_is_asked_once_more_after_the_round(self):
        for path, method in (('gp/gp-1', 'HEAD'), ('lp/program-a-1', 'GET'), ('lp/', 'GET')):
            with self.subTest(path=path), mock.patch.object(check.time, 'sleep') as rested:
                slow = Slow([path])
                found = check.snapshot(BASE, slow)
                rested.assert_called_once_with(check.REST)
                self.assertEqual(found, {**read(), 'late': [next(n for n in site() if check.address(BASE, n) == f'{BASE}/{path}')]})
                self.assertEqual(slow.asked.count((method, path)), 2)
                self.assertEqual(len(slow.asked), len(set(slow.asked)) + 2)      # the list twice, nothing else again
                self.assertSaid(self.verdict(read(), found), '통과', '한 번 쉬고 다시 물어 읽은 주소 1개')

    def test_an_address_silent_twice_is_still_unread(self):
        for path in ('gp/gp-1', 'lp/program-a-1'):
            slow = Slow([path], times=9)
            found = check.snapshot(BASE, slow)
            self.assertEqual([len(found['unread']), found['late'], 9 - slow.left[path]], [1, [], 2])
            self.assertSaid(self.verdict(read(), found), '확인 못 함', '보관 전 읽지 못한 주소 1개')

    def test_a_page_found_missing_on_the_second_asking_is_a_fault(self):
        slow = Slow(['lp/program-a-1'])
        slow.status['lp/program-a-1'] = 404
        self.assertSaid(self.verdict(check.snapshot(BASE, slow)), '실패', '열리지 않는 화면 1개')

    def test_a_silent_site_is_not_asked_again(self):
        names = [f'lp/program-x-{i}.html' for i in range(check.MANY_UNREAD + 20)]
        with mock.patch.object(check.time, 'sleep') as rested:
            found = read(site(files=dict.fromkeys(names, 'x')), status={n[:-5]: 503 for n in names})
        self.assertIn('error', found)
        rested.assert_not_called()

    def test_a_confirmed_fault_wins_over_an_unread_page(self):
        self.assertSaid(self.verdict(read(status={'lp/program-a-1': 402, 'lp/program-b-1': 404})), '실패', '읽지 못한 주소 1개')

    def test_empty_lists_are_not_a_pass(self):
        bare = {'files': {'lp/index.html': '<p>사업이 없습니다</p>'}}
        nothing = {'lp/index.html': '<p></p>', 'index.html': ''}
        for files in (site(**bare), nothing, {}):
            with self.subTest(files=len(files)):
                self.assertSaid(self.verdict(read(files)), '확인 못 함')
                self.assertSaid(self.verdict(read(files), read(files)), '확인 못 함')
        self.assertSaid(check.compare(None, read()), '확인 못 함', '읽은 기록이 없음')

    def test_a_new_upload_is_told_apart(self):
        new = site(files={'lp/program-c-1.html': '<p>새 사업</p>',
                          'lp/index.html': '<a href="program-a-1.html">가</a><a href="program-c-1.html">다</a>'})
        found = self.verdict(read(new))
        self.assertSaid(found, '통과', '새로 공개됨', '내용이 바뀐 화면 1개: index', '더해진 화면 1개: program-c-1', '빠진 사업 1건: program-b-1')
        self.assertTrue(found['republished'])

    def test_a_new_upload_elsewhere_leaves_the_lp_pages_alone(self):
        found = self.verdict(read(site(files={'index.html': '새 홈'})))
        self.assertSaid(found, '통과', 'LP 화면 내용은 그대로')

    def test_an_upload_during_the_reading_is_read_again(self):
        old, new = Site(site()), Site(site(files={'lp/program-b-1.html': '새 내용'}))
        asked = []

        def switching(url, method='GET'):
            asked.append(url)
            return (old if len(asked) < 5 else new)(url, method)
        found = check.snapshot(BASE, switching)
        self.assertTrue(all(page['as_listed'] for page in found['pages'].values()))
        self.assertEqual(found['release'], hashlib.sha256(new.list).hexdigest())


class RequestTests(unittest.TestCase):
    def ask(self, *answers):
        with mock.patch.object(check, 'urlopen', side_effect=answers) as opened, mock.patch.object(check.time, 'sleep'):
            try:
                return check.request(BASE + '/lp/'), opened.call_count
            except check.Unread as error:
                return str(error), opened.call_count

    def test_answers(self):
        def http(code):
            return HTTPError(BASE, code, '', {}, None)
        self.assertEqual(self.ask(http(404)), ((404, b''), 1))
        self.assertEqual(self.ask(http(402)), ('HTTP 402', 1))
        self.assertEqual(self.ask(*[http(503)] * 3), ('HTTP 503', 3))
        self.assertEqual(self.ask(*[URLError('x')] * 3), ('URLError', 3))


def stored(run='r9', rows=('r1', 'r9'), md5='m'):
    return {'published': {'run_id': run, 'pages_md5': md5}, 'reviews': {'count': 1, 'md5': 'v'}, 'rows': [{'run_id': r} for r in rows]}


class SummaryTests(unittest.TestCase):
    def run_after(self, outcome='success', mode='archive', report=None, site_now=None):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            result = {'mode': mode, 'status': 'ok', 'before': stored(), 'after': stored(), 'results': [{'status': 'archived'}]}
            (folder / 'result.json').write_text(json.dumps(result if report is None else report))
            quiet = contextlib.redirect_stdout(io.StringIO())
            with quiet, mock.patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(folder / 'summary.md')}):
                check.main(['before', '--base', BASE, '--out', str(folder / 'b.json')], Site(site()))
                code = check.main(['after', '--base', BASE, '--before', str(folder / 'b.json'), '--out', str(folder / 'a.json'),
                                   '--maintenance', str(folder / 'result.json'), '--outcome', outcome, '--mode', mode],
                                  site_now or Site(site()))
            return code, (folder / 'summary.md').read_text()

    def test_all_well(self):
        code, text = self.run_after()
        self.assertEqual(code, 0)
        for line in ('- 보관: 성공 (이번에 옮긴 보고서 1건)', '- 저장본 보존: 확인됨', '- 공개 화면 검사: 통과\n',
                     '새로 수집한 자료가 공개 사이트에 반영됐다는 뜻이 아닙니다'):
            self.assertIn(line, text)

    def test_a_failed_page_check_still_shows_the_archive_succeeded(self):
        for now, result in ((Site(site(), status={'lp/program-a-1': 404}), '실패'), (Site(site(), status={'*': 402}), '확인 못 함')):
            code, text = self.run_after(site_now=now)
            self.assertEqual(code, 1)
            self.assertIn('- 보관: 성공', text)
            self.assertIn(f'- 공개 화면 검사: {result}\n', text)

    def test_a_failed_archive_still_gets_its_page_check(self):
        for report, where in (({'mode': 'archive', 'status': 'error', 'stage': 'archive_reports'}, 'archive_reports 단계에서 멈춤'),
                              ({}, '결과를 남기지 못하고 멈춤')):
            _, text = self.run_after('failure', report=report)
            self.assertIn(f'- 보관: 실패 ({where})', text)
            self.assertIn('- 저장본 보존: 확인 못 함', text)
            self.assertIn('- 공개 화면 검사: 통과', text)

    def test_a_skipped_archive_is_not_called_a_failure(self):
        for mode in ('archive', 'inspect'):
            _, text = self.run_after('skipped', mode=mode, report={})
            self.assertIn('- 보관: 하지 않음 (앞 단계가 실패해 시작하지 않음)', text)
            self.assertIn('- 저장본 보존: 해당 없음', text)
            self.assertNotIn('실패\n', text)

    def test_a_finished_archive_without_a_readable_result_is_red(self):
        for mode, words in (('archive', '- 보관: 확인 못 함'), ('inspect', '- 보관: 하지 않음. 점검 작업 확인 못 함')):
            code, text = self.run_after(mode=mode, report={})
            self.assertEqual(code, 1)
            self.assertIn(words, text)
            self.assertIn('- 저장본 보존: 확인 못 함', text)
        for report, words in ((None, '읽을 수 없음'), ({'status': 'error'}, '성공이라고 적혀 있지 않음')):
            self.assertIn(words, check.maintenance('success', 'archive', report)[0])

    def test_stored_data(self):
        report = {'status': 'ok', 'before': stored(), 'after': stored(), 'results': []}
        self.assertIn('실패 (수집 이력 1건이 없어짐)', check.maintenance('success', 'archive', {**report, 'after': stored(rows=['r9'])})[1])
        self.assertIn('새 저장이나 검토가 있어', check.maintenance('success', 'archive', {**report, 'reuse_space': {'after': stored('r10', ('r1', 'r9', 'r10'))}})[1])
        first, kept, wrong = check.maintenance('success', 'inspect', {'status': 'ok', 'rows': []})
        self.assertTrue(first.startswith('보관: 하지 않음. 점검 작업 성공') and '해당 없음' in kept and not wrong)


if __name__ == '__main__':
    unittest.main()
