import contextlib
import datetime as dt
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.lp.src import lp_public_address_check as c

URL = 'https://www.kgrowth.or.kr/notice_view.asp?idx={}&str_type=1&tab=1'
TITLE = '【선정공고】「기술혁신전문펀드 7호」3차 (산업 생태계 펀드) 위탁운용사 선정계획 공고'


def growth():
    notice = lambda n, title, date: {'source_id': n, 'url': URL.format(n), 'title': title, 'date': date}
    review = lambda n: {'source_id': n, 'url': URL.format(n), 'reason': '새 공고 · 사업 연결 및 원문 검토 필요'}
    return {'notices': [notice('1147', TITLE, '2026-12-23'), notice('936', '투자 희망 기업 안내', '2026-12-20'),
                        notice('971', '지난해 공고', '2025-10-28'), notice('1070', '이미 사업이 된 공고', '2026-12-22')],
            'review': [review('1147'), review('936'), review('971')],
            'extraction_holds': [{'program_id': 'x', 'source_url': URL.format('1147'), 'reason': '출자규모: 항목 누락 또는 중복'}],
            'candidate_groups': [{'disposition': '사업 공고 아님', 'notices': [{'url': URL.format('936')}]}]}


class PublicAddress(unittest.TestCase):
    CHECK = {'program_ids': ['a', 'b', 'withdrawn-by-hand'], 'program_aliases': {'old': 'a'}, 'program_withdrawals': []}
    PAGE = '<a href="program-a.html">A</a><a href="/lp/program-b#t">B</a><a href="program-added-by-hand.html">C</a>'

    def run_tool(self, page=PAGE, *extra):
        def get(url):
            if isinstance(page, Exception):
                raise page
            return page
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as out:
            folder = Path(folder)
            for name, value in (('check', self.CHECK), ('growth', growth())):
                (folder / name).write_text(json.dumps(value))
            code = c.main(['--check', str(folder / 'check'), '--growth', str(folder / 'growth'),
                           '--output', str(folder / 'out'), '--summary', str(folder / 'summary'), *extra],
                          get=get, today=dt.date(2026, 12, 29))
            return code, out.getvalue(), json.loads((folder / 'out').read_text()), (folder / 'summary').read_text()

    def test_both_differences_are_named_and_the_run_does_not_fail(self):
        code, text, result, summary = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(result['stored_not_shown'], ['withdrawn-by-hand'])
        self.assertEqual(result['shown_not_stored'], ['added-by-hand'])
        self.assertIn('withdrawn-by-hand', summary)
        self.assertIn('added-by-hand', text)

    def test_a_read_notice_that_became_no_program_is_named_with_its_reason(self):
        _, text, result, summary = self.run_tool()
        self.assertEqual([r['title'] for r in result['held_notices']], [TITLE])
        self.assertIn('출자규모: 항목 누락 또는 중복', summary)
        self.assertIn(TITLE, text)

    def test_an_unread_address_is_not_confirmed_and_never_the_same(self):
        for page in (c.NotRead('The requested URL returned error: 403'), '<html></html>'):
            code, text, result, summary = self.run_tool(page)
            self.assertEqual((code, result['read']), (0, False))
            self.assertIn('확인 못 함', summary)
            self.assertNotIn('stored_not_shown', result)
            self.assertEqual(self.run_tool(page, '--require', 'a')[0], 1)

    def test_after_an_upload_a_named_program_must_be_shown(self):
        self.assertEqual(self.run_tool(self.PAGE, '--require', 'a', 'added-by-hand')[0], 0)
        for missing in ('withdrawn-by-hand', 'never-stored'):
            code, text, *_ = self.run_tool(self.PAGE, '--require', missing)
            self.assertEqual(code, 1)
            self.assertIn(f'::error title=Not shown at the public address::{missing}', text)

    def test_curl_asks_under_its_own_name(self):
        with patch.object(c.subprocess, 'run') as called:
            called.return_value.returncode, called.return_value.stdout = 0, b'x'
            c.curl('https://example.test/')
        command = called.call_args.args[0]
        self.assertEqual(command[0], 'curl')
        self.assertFalse({'-A', '--user-agent'} & set(command))
        self.assertFalse(any('user-agent' in str(part).lower() for part in command))

    def test_the_run_checks_the_address_after_either_save_job(self):
        text = (Path(__file__).resolve().parents[3] / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        job = re.search(r'^  check-public-lp:\n((?:    .*\n|\n)+)', text, re.M)[1]
        self.assertIn('needs: [collect, collect-fallback]', job)
        self.assertIn("needs.collect.outputs.published == 'true' || needs.collect-fallback.outputs.published == 'true'", job)
        self.assertIn('lp_public_address_check.py', job)
        self.assertNotIn('secrets.', job)


if __name__ == '__main__':
    unittest.main()
