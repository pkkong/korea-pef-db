"""Collectors that cannot read their source write a failure report, never '공고 0건'."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))


class CollectorFailureReports(unittest.TestCase):
    """A collector that cannot read its source writes a failure report, never '공고 0건'."""

    # invented people and numbers, everywhere a page can carry them
    SECRETS = ('홍길동', '김철수', 'gildong', '1234', '5678', '02-000-0000', '+82', 'example', '투자팀', '표 안의 글')
    PAGE = '''<!DOCTYPE html PUBLIC "홍길동 gildong@example.org"><?note 홍길동 010-1234-5678?>
<html lang="ko"><head><title>공지사항 | 한국교직원공제회 홍길동</title><meta name="author" content="gildong@example.org">
<style>.a:before{content:"홍길동 02-000-0000"}</style><script>var who="홍길동", tel="+82 10 1234 5678";</script></head>
<body class="sub 홍길동 tel-010-1234-5678" onload="call('+82-10-1234-5678')"><!-- 담당 투자팀 홍길동 대리 gildong@example.org -->
<div class="board-list" id="홍길동" data-owner="gildong@example.org"><ul id="%s"><li><a href="mailto:gildong%%40example.org" title="홍길동 과장(☎ 010-1234-5678)">
투자팀 홍길동 대리 +82 10 1234 5678</a><img alt="김철수 +82-2-1234-5678" src="/홍길동.png"><input value="홍길동"></li></ul></div>
<gildong@example.org>홍길동 과장(☎ 02-000-0000)</gildong@example.org><a홍길동>gildong&#64;example.org</a홍길동>
<![CDATA[홍길동 010-1234-5678]]><textarea>담당 부서 투자팀 홍길동</textarea><noscript>표 안의 글 01012345678</noscript>%s</body></html>'''

    def read_failure(self, page):
        import contextlib, io, tempfile
        import collect_ktcu_program as ktcu
        with tempfile.TemporaryDirectory() as folder:
            output, kept = Path(folder) / 'ktcu.json', Path(folder) / 'apart' / 'ktcu.html'
            said = io.StringIO()
            with patch.object(ktcu, '_get', return_value=page), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), \
                 patch.object(sys, 'argv', ['ktcu', '--output', str(output), '--failed-outline', str(kept)]):
                with self.assertRaises(ValueError) as error:
                    ktcu.main()
            files = {p.name: p.read_text() for p in Path(folder).rglob('*') if p.is_file()}
        self.assertEqual(sorted(files), ['ktcu.html', 'ktcu.json'])
        return files, json.loads(files['ktcu.json']), said.getvalue() + str(error.exception)

    def test_no_text_of_an_unread_page_is_kept_anywhere(self):
        import hashlib
        import re
        for encoding in ('utf-8', 'cp949'):
            page = (self.PAGE % ('changed', '')).replace('☎', 'T').encode(encoding)
            if encoding == 'cp949':
                # the collector itself reads utf-8 only; the outline is read in the page's own charset
                from lp_collection_failure import outline
                files = {'ktcu.html': outline(page)}
                said = ''
            else:
                files, value, said = self.read_failure(page)
                failed = value['failed_response']
                self.assertEqual((value['notices'], failed['bytes'], failed['sha256']), ([], len(page), hashlib.sha256(page).hexdigest()))
                self.assertIn('Missing or duplicate KTCU board container', value['error'])
                self.assertEqual((failed['title_length'], failed['title_names_institution'], failed['elements_with_id']), (19, True, {'ulList': 0}))
                self.assertEqual(failed['address'], 'www.ktcu.or.kr/PPW-CSB-000101')
                self.assertEqual(set(failed), {'address', 'status', 'received_at', 'sha256', 'bytes', 'title_length',
                                               'title_names_institution', 'outline_kept', 'elements_with_id'})
            for name, text in {**files, 'log': said}.items():
                for secret in self.SECRETS:
                    if name == 'ktcu.json' and secret.isdigit():
                        text = re.sub(r'"(?:sha256|received_at|checked_at)": "[^"]*"', '', text)
                    if name == 'ktcu.html' and secret.isdigit():
                        text = text.split('\n', 1)[1]        # the first line is the original's fingerprint
                    with self.subTest(file=name, encoding=encoding, secret=secret):
                        self.assertNotIn(secret, text)
            self.assertNotRegex(files['ktcu.html'], '[가-힣@+]|href|alt=|title=|value=|data-|onload|<script|<style|var who')
            self.assertIn('<body class="sub other other">\n', files['ktcu.html'])
            self.assertIn('<div id="other" class="board-list">\n<ul id="changed">\n<li>\n<a>\n[', files['ktcu.html'])

    def test_the_outline_alone_shows_the_same_missing_or_duplicate_board(self):
        from ktcu_listing import board_container
        from lp_board_adapters_pensions import _Document
        from lp_collection_failure import outline
        hidden = '<script>var x=\'<ul id="ulList">\';</script><!-- <ul id="ulList"> -->'
        boards = {'missing': ('changed', ''), 'only in a script or comment': ('changed', hidden),
                  'another tag': ('changed', '<div id="ulList"></div>'), 'nearly the name': ('ulList ', ''),
                  'twice': ('ulList', '<ul id="ulList"></ul>'), 'one': ('ulList', hidden), 'left open': ('ulList', '<ul id="ulList"><li>')}

        def answer(html):
            try:
                node = board_container(_Document(html).root)
                return 'one', len(list(node.nodes('li')))
            except ValueError as error:
                return str(error)
        seen = {}
        for name, parts in boards.items():
            page = self.PAGE % parts
            seen[name] = answer(page)
            with self.subTest(board=name):
                self.assertEqual(answer(outline(page.encode())), seen[name])
        self.assertEqual({n for n, a in seen.items() if a == ('one', 1)}, {'one'})
        self.assertEqual({a for n, a in seen.items() if n != 'one'}, {'Missing or duplicate KTCU board container'})
        # and through the collector itself
        _, value, _ = self.read_failure((self.PAGE % boards['twice']).encode())
        self.assertEqual(value['failed_response']['elements_with_id'], {'ulList': 2})

    def test_only_an_outline_passes_the_check_before_upload(self):
        from lp_collection_failure import is_outline, outline
        good = outline((self.PAGE % ('ulList', '')).encode())
        self.assertTrue(is_outline(good))
        head, body = good.split('\n', 1)
        for bad in (self.PAGE % ('ulList', ''), body, '', good + 'a word', good + '<!-- note -->\n', good + '<a href="x">\n', good + '<gildong>\n',
                    good + '<p class="tel-010-1234-5678">\n', good + '<p id="홍길동">\n', good + '[12 letters]\n', head + ' 홍길동\n'):
            with self.subTest(bad=bad[-40:]):
                self.assertFalse(is_outline(bad))

    def test_the_report_names_host_and_path_only(self):
        from lp_collection_failure import LastResponse, report

        def fetch(url):
            fetch.last = {'status': 200, 'final_url': 'https://www.ktcu.or.kr/login;jsessionid=ABC?name=gildong#x'}
            return b'%PDF-1.7 gildong'
        last = LastResponse(fetch)
        last('https://www.ktcu.or.kr/PPW-CSB-000101?curPage=1')
        failed = report('2026-12-31T00:00:00+00:00', ValueError('x'), last, Path('/nonexistent/never-written'))['failed_response']
        self.assertEqual((failed['status'], failed['address']), (200, 'www.ktcu.or.kr/login'))
        self.assertFalse(failed['outline_kept'])                # a file that is not a page leaves no outline
        self.assertNotIn('gildong', json.dumps(failed))

    def test_growth_failure_writes_a_report_and_lets_the_run_continue(self):
        import tempfile
        import collect_kgrowth_programs as growth
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'kgrowth.json'
            with patch.object(growth, 'collect', side_effect=TimeoutError('listing timed out')), \
                 patch.object(sys, 'argv', ['kgrowth', '--output', str(output)]):
                growth.main()
            value = json.loads(output.read_text())
        self.assertEqual((value['notices'], value['programs']), ([], []))
        self.assertEqual(value['error'], 'TimeoutError: listing timed out')

    def test_priority_loader_keeps_the_collectors_own_cause(self):
        import tempfile
        from datetime import datetime, timezone
        import collect_priority_lp_programs as priority
        now = datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'ktcu.json'
            path.write_text(json.dumps({'checked_at': now, 'notices': [],
                                        'error': 'ValueError: Missing or duplicate KTCU board container'}))
            result = priority.collect(checked_at=now, collectors={
                'ktcu': lambda: priority.load_ktcu_collection(path, now, {'title': 't'})})
        self.assertIn('Missing or duplicate KTCU board container', result['sources']['ktcu']['error'])
        self.assertEqual(result['sources']['ktcu']['notices'], [])


class PageTitle(unittest.TestCase):
    def test_the_title_is_read_in_the_charset_the_page_declares(self):
        from lp_collection_failure import page_title
        title = '교직원 공제회 공지'
        euc = b'<html><head><meta http-equiv="Content-Type" content="text/html; charset=euc-kr"><title>' + title.encode('cp949') + b'</title>'
        self.assertEqual(page_title(euc), title)
        undeclared = b'<title>' + title.encode('cp949') + b'</title>'
        self.assertEqual(page_title(undeclared), title)
        self.assertEqual(page_title('<meta charset="utf-8"><title> 공지 \n 목록 </title>'.encode()), '공지 목록')
        self.assertEqual(page_title(b'<p>no title</p>'), '')


class GrowthOutage(unittest.TestCase):
    def test_growth_failure_is_listed_as_not_read(self):
        import tempfile
        import report_lp_source_outages as report
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for name in ('priority', 'shared', 'kfinco', 'institution'):
                (folder / name).write_text(json.dumps({'sources': {}, 'notices': [], 'holds': []}))
            (folder / 'growth').write_text(json.dumps({'notices': [], 'error': 'TimeoutError: listing timed out'}))
            rows = report.outages(folder / 'priority', folder / 'shared', folder / 'kfinco', folder / 'institution',
                                  folder / 'growth')
        self.assertEqual(rows, [{'source': 'kgrowth', 'reason': 'TimeoutError: listing timed out'}])


if __name__ == '__main__':
    unittest.main()
