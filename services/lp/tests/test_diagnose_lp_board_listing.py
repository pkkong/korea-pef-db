import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from services.lp.src import diagnose_lp_board_listing as probe


class BoardListingDiagnosticTest(unittest.TestCase):
    def test_sema_plan_reads_bare_listing_and_page_one_of_each_search(self):
        config = probe.load_configs(include_pending=True)['sema']
        urls = probe.first_page_urls(config)
        self.assertEqual(urls[0], 'https://www.sema.or.kr/')
        self.assertEqual(urls[1], config['listing_url'])
        self.assertEqual(len(urls), 2 + len(config['searches']))
        for url, word in zip(urls[2:], config['searches']):
            query = parse_qs(urlsplit(url).query)
            self.assertEqual(query['searchWrd'], [word])
            self.assertEqual(query['pageIndex'], ['1'])
            self.assertEqual(query['menuNo'], ['200017'])

    def test_keeps_every_gone_response_and_follows_only_same_host_redirects(self):
        calls = []

        def acquire(url, referer):
            calls.append(url)
            if url.endswith('main.do') or url.endswith('.kr/'):
                body = '<html><title>과학기술인공제회</title><a href="/sema/bbs/B0000099/list.do?menuNo=1">공지</a></html>'
                return 200, url, {'Content-Type': 'text/html'}, body.encode()
            if 'searchWrd' not in url:
                return 302, url, {'Location': '/sema/main.do'}, b''
            return 410, url, {'Content-Type': 'text/html', 'Server': 'waf'}, b'<html>Gone</html>'

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'diag'
            report = probe.check(out, 'sema', acquire=acquire, pause=0)
            summary = json.loads((out / 'summary.json').read_text())
            self.assertFalse(report['all_ok'])
            self.assertEqual(summary['database_writes'], 0)
            self.assertFalse(summary['published'])
            root, bare, *searches = report['requests']
            self.assertEqual(root['hops'][0]['title'], '과학기술인공제회')
            self.assertEqual(root['hops'][0]['links'], ['/sema/bbs/B0000099/list.do?menuNo=1'])
            self.assertIn('Gone', searches[0]['hops'][0]['excerpt'])
            self.assertEqual([hop['http_status'] for hop in bare['hops']], [302, 200])
            self.assertEqual(bare['hops'][1]['url'], 'https://www.sema.or.kr/sema/main.do')
            self.assertTrue(all(entry['http_status'] == 410 for entry in searches))
            for entry in report['requests']:
                for hop in entry['hops']:
                    self.assertTrue((out / hop['file']).exists())
                    self.assertEqual(len(hop['sha256']), 64)

    def test_stops_at_a_redirect_to_another_host(self):
        def acquire(url, referer):
            return 302, url, {'Location': 'https://example.com/elsewhere'}, b''

        with tempfile.TemporaryDirectory() as tmp:
            report = probe.check(Path(tmp) / 'diag', 'sema', acquire=acquire, pause=0)
        self.assertTrue(all(entry['stopped'] == 'redirect to another host or scheme' for entry in report['requests']))
        self.assertTrue(all(len(entry['hops']) == 1 for entry in report['requests']))

    def test_association_board_reads_root_and_listing_and_keeps_timeouts(self):
        listing = b'<html><table><tr><td><a href="view.do?seq=27">PE notice</a></td></tr></table></html>'

        def acquire(url, referer):
            if url.endswith('.kr/'):
                raise TimeoutError('timed out')
            return 200, url, {'Content-Type': 'text/html'}, listing

        with tempfile.TemporaryDirectory() as tmp:
            report = probe.check(Path(tmp) / 'diag', 'kofia_212', acquire=acquire, pause=0,
                                 token='t', fetch_regional=lambda *a: self.fail('worker used for 212'))
        root, bare = report['requests']
        self.assertEqual(root['url'], 'https://www.kofia.or.kr/')
        self.assertEqual(root['transport_error'], 'TimeoutError')
        self.assertEqual(root['transport_detail'], 'timed out')
        self.assertEqual(bare['url'], probe.shared.CHANNELS['kofia_212'])
        self.assertEqual(bare['rows'], 1)
        self.assertTrue(report['all_ok'])
        self.assertNotIn('regional', report)

    def test_kofia17_also_reads_the_bare_listing_through_the_seoul_worker(self):
        listing = b'<html><table><tr><td><a href="view.do?seq=5">notice</a></td></tr></table></html>'
        seen = []

        def worker(url, referer, token):
            seen.append((url, referer, token))
            return listing

        def acquire(url, referer):
            raise TimeoutError('timed out')

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'diag'
            report = probe.check(out, 'kofia_17', acquire=acquire, pause=0, token='tok', fetch_regional=worker)
            self.assertTrue((out / 'regional.bin').exists())
        self.assertFalse(report['all_ok'])
        self.assertEqual(seen, [(probe.shared.CHANNELS['kofia_17'], None, 'tok')])
        self.assertEqual(report['regional']['rows'], 1)
        self.assertEqual(report['regional']['via'], 'seoul_worker')

        with tempfile.TemporaryDirectory() as tmp:
            failed = probe.check(Path(tmp) / 'diag', 'kofia_17', acquire=acquire, pause=0, token='tok',
                                 fetch_regional=lambda *a: (_ for _ in ()).throw(ValueError('regional KOFIA17 source unavailable HTTP 502')))
        self.assertIn('HTTP 502', failed['regional']['transport_error'])

        with tempfile.TemporaryDirectory() as tmp:
            untokened = probe.check(Path(tmp) / 'diag', 'kofia_17', acquire=acquire, pause=0)
        self.assertNotIn('regional', untokened)

    def test_rejects_unknown_channel_before_any_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                probe.check(Path(tmp) / 'diag', 'nope', acquire=lambda *a: self.fail('requested'), pause=0)

    def test_detail_read_keeps_raw_page_and_logs_changed_download_tags(self):
        page = ('<html><div id="contents"><div class="file-wrap"><ul><li><em>첨부파일 공고.hwp</em>'
                '<a href="/fileDown.do?id=abc">내려받기</a></li></ul></div></div></html>')
        detail_url = 'https://www.kbiz.or.kr/ko/contents/bbs/view.do?seq=1&topFixYn=N&mnSeq=211'

        def acquire(url, referer):
            return 200, url, {'Content-Type': 'text/html'}, page.encode()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'diag'
            report = probe.check(out, 'kbiz', acquire=acquire, pause=0, detail_url=detail_url)
            entry = report['detail']
            self.assertEqual(entry['http_status'], 200)
            self.assertIn('parse_error', entry)
            self.assertEqual(entry['hops'][0]['file_tags'], ['<a href="/fileDown.do?id=abc">'])
            self.assertTrue((out / entry['hops'][0]['file']).exists())
            with self.assertRaises(ValueError):
                probe.check(Path(tmp) / 'other', 'kbiz', acquire=acquire, pause=0,
                            detail_url='https://example.com/view.do')


if __name__ == '__main__':
    unittest.main()


class KfincoSpanTest(unittest.TestCase):
    def test_reads_oldest_bare_page_and_keyword_pages_without_writing(self):
        calls = []

        def acquire(url, referer):
            calls.append(url)
            query = parse_qs(urlsplit(url).query, keep_blank_values=True)
            word, page = query['searchKeyword'][0], int(query['page'][0])
            if word == '':
                total = 95
                date = '2019-03-04' if page == 10 else '2026-11-20'
            elif word == '사모':
                total, date = 12, '2025-06-01'
            else:
                total, date = 0, None
            rows = [] if date is None else [{'ntCode': 'NT20260101000000', 'ntTitle': f'{word} 공지',
                                             'ntDate': date, 'closed': 0}]
            body = json.dumps({'success': True, 'list': rows, 'totalCount': total}, ensure_ascii=False)
            return 200, url, {'Content-Type': 'application/json'}, body.encode()

        config = probe.load_configs(include_pending=True)['kfinco']
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            span = probe.kfinco_span(out, config, acquire=acquire, pause=0)
            for entry in span['reads']:
                self.assertTrue((out / entry['file']).exists())
        self.assertEqual(span['bare_total'], 95)
        self.assertEqual(span['oldest_bare_date'], '2019-03-04')
        searched = [(e['search'], e['page']) for e in span['reads']]
        self.assertEqual(searched[:2], [('', 1), ('', 10)])
        self.assertIn(('사모', 2), searched)
        self.assertNotIn(('사모', 3), searched)
        self.assertTrue(all(urlsplit(u).hostname == 'www.kfinco.co.kr' for u in calls))


class DetailTailTest(unittest.TestCase):
    def test_detail_hop_keeps_text_tail_and_whether_the_page_ended(self):
        config = probe.load_configs(include_pending=True)['sema']
        host = probe.urlsplit(config['listing_url']).hostname

        def acquire(url, referer):
            return 200, url, {}, '<html><body><p>메뉴</p><div>본문 끝 문장</div>'.encode()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            entry = probe.detail(out, f'https://{host}/x/view.do?id=1', config, acquire)
        hop = entry['hops'][0]
        self.assertFalse(hop['ends_html'])
        self.assertTrue(hop['text_tail'].endswith('본문 끝 문장'))


class ExtraListingTest(unittest.TestCase):
    def test_extra_listing_on_same_host_logs_view_ids_when_adapter_rejects_page(self):
        page = '<html><table><tr><td><a onclick="goView(151242, \'N\')">노란우산 PE 운용사 선정</a></td></tr></table></html>'
        url = 'https://www.kbiz.or.kr/ko/contents/bbs/list.do?mnSeq=207&schFld=ttl&schTxt=%EB%85%B8%EB%9E%80%EC%9A%B0%EC%82%B0'

        def acquire(target, referer):
            return 200, target, {}, page.encode()

        with tempfile.TemporaryDirectory() as tmp:
            report = probe.check(Path(tmp) / 'diag', 'kbiz', acquire=acquire, pause=0, listing_urls=(url,))
            entry = report['extra_listings'][0]
            self.assertEqual(entry['http_status'], 200)
            self.assertTrue((Path(tmp) / 'diag' / entry['file']).exists())
            if 'rows' not in entry:
                self.assertEqual(entry['view_ids'], ['151242'])
                self.assertEqual(entry['row_texts'], ['노란우산 PE 운용사 선정'])
            self.assertFalse(report['published'])
            for bad in ('https://example.com/list.do', 'https://www.kbiz.or.kr/ko/contents/bbs/view.do?seq=1'):
                with self.assertRaises(ValueError):
                    probe.check(Path(tmp) / bad[-6:].replace('/', '_'), 'kbiz', acquire=acquire, pause=0,
                                listing_urls=(bad,))


    def test_extra_listing_without_table_rows_logs_text_after_each_post_control(self):
        page = ('<html><ul><li><a href="#" onclick="goView(151242, \'N\')"><p>노란우산 운용사 선정</p></a>'
                '<span>2021.12.03</span></li></ul></html>')
        url = 'https://www.kbiz.or.kr/ko/contents/bbs/list.do?mnSeq=207&schFld=ttl&schTxt=x'
        with tempfile.TemporaryDirectory() as tmp:
            report = probe.check(Path(tmp) / 'diag', 'kbiz', acquire=lambda u, r: (200, u, {}, page.encode()),
                                 pause=0, listing_urls=(url,))
        entry = report['extra_listings'][0]
        if 'rows' not in entry:
            self.assertEqual(entry['row_texts'], ['노란우산 운용사 선정 2021.12.03'])


class DecodeTest(unittest.TestCase):
    def test_kdb_press_channel_reads_only_the_press_board_json_search(self):
        from services.lp.src import lp_board_adapters_banks as banks
        config = {'institution_id': 'kdb', 'listing_url': banks.KDB_PRESS_BOARD, 'search_terms': ['성장지원펀드'], 'pages': 1}
        url = banks.listing_requests(config)[0]['url']
        page = json.dumps({'ITR_BLB_ID': 'SMR024', 'COMMON_HEAD': {'ERROR': False},
                           'HEADER_STD_WEB': {'TOT_PAG_ROW_CNT': '1'},
                           'STDLIST_REC': [{'ITR_NAC_ID_MNG_SNO': '170001', 'FST_ENR_DTM': '20200429090000',
                                            'NAC_CONE_TTL': '2020년 성장지원펀드 위탁운용사 선정'}]}, ensure_ascii=False)

        def acquire(target, referer):
            return 200, target, {}, page.encode('utf-8')

        with tempfile.TemporaryDirectory() as tmp:
            report = probe.check(Path(tmp) / 'diag', 'kdb_press', acquire=acquire, pause=0, listing_urls=(url,))
            entry = report['extra_listings'][0]
            self.assertEqual(entry['rows'], [{'date': '2020-04-29', 'source_id': 'kdb:170001',
                                              'title': '2020년 성장지원펀드 위탁운용사 선정'}])
            self.assertFalse(report['published'])
            notice_board = url.replace('SMR024', 'STD119')
            for bad in (notice_board, 'https://www.kdb.co.kr/BOUBUF02N00.act?x=1', 'https://example.com/BOUBUF01R01.jct'):
                with self.assertRaises(ValueError):
                    probe.check(Path(tmp) / str(abs(hash(bad))), 'kdb_press', acquire=acquire, pause=0,
                                listing_urls=(bad,))
            with self.assertRaises(ValueError):  # the notice-board channel keeps the listing-path rule
                probe.check(Path(tmp) / 'kdb', 'kdb', acquire=acquire, pause=0, listing_urls=(url,))

    def test_euc_kr_page_with_one_stray_byte_stays_readable(self):
        raw = '고용보험기금 제안서 접수 안내'.encode('cp949') + b'\xa0'
        self.assertIn('고용보험기금 제안서 접수 안내', probe._decode(raw))
