import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from services.lp.src import diagnose_lp_truefriend_notices as probe


def page_html(rows):
    body = ''.join(
        f'<tr><td>{num}</td><td class="tit"><a href="/main/customer/notice/Notice.jsp?cmd=TF04ga000002'
        f'&amp;currentPage=1&amp;num={num}">{title}</a></td><td>{day}</td></tr>' for num, title, day in rows)
    return f'<html><body><table><tr><th>번호</th><th>제목</th><th>등록일</th></tr>{body}</table></body></html>'


class TruefriendSweepTest(unittest.TestCase):
    def test_parses_rows_and_marks_fund_candidates(self):
        html = page_html([(31001, '고용보험기금 PEF 위탁운용사 선정 결과', '2021.03.02'),
                          (31002, '시스템 점검 안내', '2021.03.05')])
        rows = probe.parse_rows(html)
        self.assertEqual([r['num'] for r in rows], [31001, 31002])
        self.assertEqual(rows[0]['date'], '2021-03-02')
        self.assertTrue(probe.is_candidate(rows[0]['title']))
        self.assertFalse(probe.is_candidate(rows[1]['title']))

    def test_sweeps_each_year_until_a_short_page_and_keeps_raw_responses(self):
        calls = []

        def acquire(url):
            calls.append(url)
            query = parse_qs(urlsplit(url).query, keep_blank_values=True)
            year, page = query['fromDate'][0][:4], int(query['currentPage'][0])
            self.assertEqual(query['toDate'][0], f'{year}.12.31')
            count = probe.ROWS if page == 1 else 3
            rows = [(int(year) * 1000 + page * 100 + i, f'공지 {i}', f'{year}.05.{i % 28 + 1:02d}')
                    for i in range(count)]
            if year == '2022' and page == 2:
                rows[0] = (999999, '고용보험기금 사모투자 위탁운용사 선정 공고', '2022.06.01')
            return 200, url, {'Content-Type': 'text/html; charset=UTF-8'}, page_html(rows).encode()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out'
            report = probe.sweep(out, [2021, 2022], acquire=acquire, pause=0)
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(y['complete'] for y in report['years'].values()))
            self.assertEqual(report['notice_count'], 2 * (probe.ROWS + 3))
            self.assertEqual([c['num'] for c in report['candidates']], [999999])
            self.assertIn('num=999999', report['candidates'][0]['url'])
            self.assertEqual(report['database_writes'], 0)
            saved = json.loads((out / 'summary.json').read_text())
            self.assertEqual(len(saved['years']['2021']['pages']), 2)
            self.assertTrue((out / '2022-p02.html').read_bytes().startswith(b'<html>'))

    def test_blocked_response_is_kept_without_claiming_completion(self):
        def acquire(url):
            return 403, url, {'Content-Type': 'text/html'}, b'<html>blocked</html>'

        with tempfile.TemporaryDirectory() as tmp:
            report = probe.sweep(Path(tmp) / 'out', [2020], acquire=acquire, pause=0)
            year = report['years']['2020']
            self.assertFalse(year['complete'])
            self.assertEqual(year['pages'][0]['http_status'], 403)
            self.assertEqual(report['notice_count'], 0)


if __name__ == '__main__':
    unittest.main()
