import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from services.lp.src import diagnose_lp_geps_news as probe


def page_html(rows):
    body = ''.join(
        f'<tr><td>{num}</td><td class="sj"><a href="/notiCommunication_news/{num}">{title}</a></td>'
        f'<td class="writngDe">{day}</td></tr>' for num, title, day in rows)
    return ('<html><body><table><tr><th>번호</th><th>제목</th><th class="writngDe">등록일</th></tr>'
            f'{body}</table></body></html>')


DETAIL = ('<html><body><div class="d-flex justify-content-between border-bottom"><h6>국내 사모대체 블라인드 펀드(PEF) '
          '위탁운용사 3곳 선정</h6><h6>2022-06-10</h6></div><div class="viewCtn"><p>공무원연금공단은 국내 블라인드 PEF '
          '위탁운용사로 A·B·C를 선정했다.</p></div><a class="file" href="/comm/getFile?srvcId=BBSTY1&amp;fileUuid=' + 'a' * 32
          + '">보도자료.hwp</a></body></html>')


class GepsNewsSweepTest(unittest.TestCase):
    def test_parses_rows_and_marks_pe_candidates(self):
        rows = probe.parse_rows(page_html([(9312, '국내 사모대체 블라인드 펀드(PEF) 위탁운용사 3곳 선정', '2022-06-10'),
                                           (9313, '공무원 연금 수급자 행사 안내', '2022.6.11')]))
        self.assertEqual([r['num'] for r in rows], [9312, 9313])
        self.assertEqual(rows[1]['date'], '2022-06-11')
        self.assertTrue(probe.is_candidate(rows[0]['title']))
        self.assertFalse(probe.is_candidate(rows[1]['title']))

    def test_detail_keeps_body_and_same_host_attachments(self):
        detail = probe.parse_detail(DETAIL, 'https://www.geps.or.kr/notiCommunication_news/9312')
        self.assertIn('위탁운용사 3곳 선정', detail['title'])
        self.assertEqual(detail['date'], '2022-06-10')
        self.assertIn('A·B·C를 선정', detail['body'])
        self.assertEqual(detail['attachments'][0]['name'], '보도자료.hwp')

    def test_walks_until_older_than_start_year_then_searches_and_reads_candidates(self):
        calls = []

        def acquire(url, referer=None):
            calls.append(url)
            if urlsplit(url).path == '/comm/getFile':
                raise OSError('attachment not served in this test')
            if '/notiCommunication_news/' in urlsplit(url).path:
                return DETAIL.encode()
            query = parse_qs(urlsplit(url).query)
            page = int(query['curPage'][0])
            if 'srchText' in query:
                rows = [(9312, '국내 사모대체 블라인드 펀드(PEF) 위탁운용사 3곳 선정', '2022-06-10')] if page == 1 else []
                return page_html(rows).encode()
            year = 2024 - page
            rows = [(year * 10 + i, f'보도 {i}', f'{year}-05-0{i + 1}') for i in range(5)]
            if page == 2:
                rows[0] = (9312, '국내 사모대체 블라인드 펀드(PEF) 위탁운용사 3곳 선정', '2022-06-10')
            return page_html(rows).encode()

        with tempfile.TemporaryDirectory() as tmp:
            report = probe.sweep(Path(tmp) / 'out', 2020, acquire=acquire, pause=0, searches=('PEF',))
            listing_pages = [p['page'] for p in report['listing']['pages']]
            self.assertEqual(listing_pages, [1, 2, 3, 4, 5])  # page 5 holds 2019 rows
            self.assertTrue(report['listing']['complete'])
            self.assertTrue(report['searches']['PEF']['complete'])
            self.assertEqual([c['num'] for c in report['candidates']], [9312])
            self.assertIn('A·B·C를 선정', report['candidates'][0]['body'])
            self.assertEqual(report['candidates'][0]['title'], '국내 사모대체 블라인드 펀드(PEF) 위탁운용사 3곳 선정')
            self.assertFalse(report['published'])
            self.assertEqual(report['database_writes'], 0)
            saved = json.loads((Path(tmp) / 'out' / 'summary.json').read_text())
            self.assertEqual(saved['notice_count'], report['notice_count'])
            self.assertTrue(all(urlsplit(u).hostname == 'www.geps.or.kr' for u in calls))


if __name__ == '__main__':
    unittest.main()
