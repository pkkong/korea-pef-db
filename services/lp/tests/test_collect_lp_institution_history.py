import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src import collect_lp_institution_boards as boards
from services.lp.src import collect_lp_institution_history as history
from services.lp.tests.test_lp_board_adapters_pensions import TP_LIST, TP_DETAIL

STAMP = '2026-11-14T15:00:00+00:00'


def tp_fetch(detail=TP_DETAIL):
    listing, detail = ['<html>' + s + '</html>' for s in (TP_LIST, detail)]
    calls = []
    def fetch(url, referer=None):
        calls.append(url)
        if 'detail.do?' in url:
            return detail.encode()
        if 'download' in url or 'fileDown' in url or url.endswith('.zip'):
            return b'not a real zip'
        return listing.encode()
    fetch.calls = calls
    return fetch


class InstitutionHistoryTests(unittest.TestCase):
    def test_listing_only_board_keeps_every_window_row_and_reads_only_pe_details(self):
        from urllib.parse import parse_qs, urlsplit
        calls = []
        detail = ('<html><p class="title">2025년 우체국보험 국내 블라인드 PEF 위탁운용사 선정 공고</p>'
                  '<table><tr><th>작성일시</th><td>2025-06-02 10:00</td></tr>'
                  '<tr><td colspan="4" class="tb_contents">국내 블라인드 PEF 모집</td></tr></table>'
                  '<a href="/download.es?filename=1.pdf&amp;bid=0041&amp;list_no=21&amp;seq=1">공고문</a></html>')
        def fetch(url):
            calls.append(url)
            if 'act=view' in url:
                return detail.encode()
            if 'download.es' in url:
                return b'%PDF-1.4 not really'
            q = parse_qs(urlsplit(url).query)
            controls = (f'<input name="keySDate" value="{q["keySDate"][0]}">'
                        f'<input name="keyEDate" value="{q["keyEDate"][0]}">')
            rows = ('<table><tr><td><a href="/board.es?bid=0041&act=view&list_no=21" title="2025년 우체국보험 국내 블라인드 PEF 위탁운용사 선정 공고">a</a></td><td>2025-06-02</td></tr>'
                    '<tr><td><a href="/board.es?bid=0041&act=view&list_no=20" title="우체국예금 국내주식 위탁운용사 선정 공고">b</a></td><td>2024-03-04</td></tr></table>')
            return ('<html><form>' + controls + '</form>' + rows + '</html>').encode()
        bundle = history.collect_listing_only('koreapost', '2024-01-01', '2025-12-31', max_pages=1, page_budget=2,
                                              checked_at=STAMP, fetch_factory=lambda *a: fetch)
        self.assertFalse(bundle['listing_only'])
        # Only the PE title gets its detail page; the domestic-equity mandate stays a listing row.
        self.assertEqual([n['source_id'] for n in bundle['notices']], ['0041:21'], bundle['holds'])
        self.assertEqual([u for u in calls if 'act=view' in u and 'list_no=20' in u], [])
        n = bundle['notices'][0]
        self.assertEqual(len(n['attachment_hashes']), 1)
        self.assertEqual(len(n['attachment_read_errors']), 1)
        index = bundle['listing']['row_index']
        self.assertEqual([r['date'] for r in index], ['2025-06-02', '2024-03-04'])
        self.assertTrue(index[0]['candidate'])
        self.assertEqual(bundle['candidate_count'], sum(r['candidate'] for r in index))
        self.assertEqual(history.summary(bundle)['listing_rows'], 2)
        with self.assertRaises(ValueError):
            history.collect_listing_only('tp', '2024-01-01', '2025-12-31')

    def test_koreapost_history_reads_domestic_credit_titles_only(self):
        t = history.koreapost_credit_title
        self.assertTrue(t('[우정사업본부 공고 2024-56호] 2024년 우체국예금 국내 선순위 인수금융 위탁운용사 모집 공고'))
        self.assertTrue(t('(우체국예금) 국내 중순위 인수금융 우선협상대상 운용사 선정 결과 알림'))
        self.assertTrue(t('[우정사업본부 공고 2025-20호] 2025년 우체국예금 국내 PEF 크레딧전략 위탁운용사 모집 공고'))
        self.assertFalse(t('우체국예금 국내인프라 대출형 블라인드펀드 위탁운용사 선정 결과 알림'))
        self.assertFalse(t('우체국금융 국내부동산 대출형 블라인드펀드 1차 정량평가 결과'))
        self.assertFalse(t('우체국예금 해외PEF 멀티전략 SMA 위탁운용사 우선협상대상자 선정 결과 알림'))
        self.assertFalse(t('우체국예금 국내주식 위탁운용사 선정 공고'))

    def test_ktcu_history_uses_title_searches_and_reads_pe_details(self):
        from urllib.parse import parse_qs, urlsplit
        rows = {'PEF': [('44569', '2021년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정 공고', '2021-04-30'),
                        ('44100', '2019년 PEF 블라인드 펀드 위탁운용사 선정 공고', '2019-05-02')],
                '블라인드': [('44569', '2021년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정 공고', '2021-04-30'),
                             ('44652', '2022년 한국교직원공제회 VC 블라인드 펀드 위탁운용사 선정 공고', '2022-07-01')]}
        detail = ('<html><div class="notice-tit"><h3>2021년 한국교직원공제회 PEF 블라인드 펀드 위탁운용사 선정 공고</h3>'
                  '<span class="date">2021-04-30</span></div><div class="notice-cont"><p>한국교직원공제회는 PEF 블라인드 펀드 '
                  '위탁운용사를 다음과 같이 선정하고자 합니다.</p></div>'
                  '<a href="/comm/getFile?fileId=abc&amp;fileSn=1">공고문.pdf</a></html>')
        calls = []
        def fetch(url):
            calls.append(url)
            if url.endswith('/PPW-CSB-000101/44569'):
                return detail.encode()
            if '/comm/getFile?' in url:
                return b'%PDF-1.4 not really'
            q = parse_qs(urlsplit(url).query, keep_blank_values=True)
            term, page = q['srchText'][0], int(q['curPage'][0])
            items = ''.join(f'<li><span class="num">{i}</span><a href="javascript:fn_view(\'{ident}\')">{title}</a>'
                            f'<span class="date">{day}</span></li>' for i, (ident, title, day) in enumerate(rows[term], 1))
            return (f'<html><input name="srchText" value="{term}"><div class="sort-tit">총 2 건 ({page}/1 페이지)</div>'
                    f'<ul id="ulList">{items}</ul></html>').encode()
        bundle = history.collect_listing_only('ktcu', '2020-01-01', '2023-12-31', max_pages=3, page_budget=10,
                                              checked_at=STAMP, fetch_factory=lambda *a: fetch)
        self.assertFalse(bundle['listing_only'])
        self.assertTrue(all('srchText=&' not in u for u in calls if 'curPage' in u))
        self.assertEqual([n['source_id'] for n in bundle['notices']], ['44569'], bundle['holds'])
        n = bundle['notices'][0]
        self.assertIn('detail_response_base64', n['discovery_provenance'])
        self.assertEqual(len(n['attachment_hashes']), 1)
        self.assertEqual(len(n['attachment_read_errors']), 1)
        # The VC title and the 2019 row never get a detail request.
        self.assertFalse(any(u.endswith(('/44652', '/44100')) for u in calls))

    def test_kexim_history_keeps_fund_notice_details_and_first_attachment(self):
        listing = ('<html><div class="notice-list">'
                   '<div class="notice-list-item"><span class="subject"><a href="/HPHKBI039M01/107183?curPage=12">'
                   '한국수출입은행 2024년 상반기 펀드 출자사업 공고</a></span><span title="작성일">2024.03.25</span></div>'
                   '<div class="notice-list-item"><span class="subject"><a href="/HPHKBI039M01/107024?curPage=12">'
                   '한국수출입은행 인터넷 서비스 작업 안내</a></span><span title="작성일">2024.03.15</span></div>'
                   '</div></html>')
        detail = ('<h1 class="detail-view-title">한국수출입은행 2024년 상반기 펀드 출자사업 공고</h1>'
                  '<span title="작성일">2024.03.25</span><div class="detail-view-box"><p>출자사업 공고</p></div>'
                  '<div class="detail-view-file"><a href="/comm/getFile?upperNo=107183&amp;fileNo=1">공고문.hwp</a></div>')
        calls = []
        def fetch(url):
            calls.append(url)
            if url.endswith('/107183'):
                return detail.encode()
            if 'getFile' in url:
                return b'not a document'
            return listing.encode()
        bundle = history.collect_listing_only('kexim', '2024-01-01', '2025-12-31', max_pages=1, page_budget=2,
                                              checked_at=STAMP, fetch_factory=lambda *a: fetch)
        self.assertFalse(bundle['listing_only'])
        self.assertEqual(len(bundle['notices']), 1, bundle['holds'])
        n = bundle['notices'][0]
        url = 'https://www.koreaexim.go.kr/comm/getFile?upperNo=107183&fileNo=1'
        self.assertEqual(n['source_id'], '107183')
        self.assertEqual(n['attachment_hashes'], {url: __import__('hashlib').sha256(b'not a document').hexdigest()})
        self.assertNotIn('raw_base64', n['attachment_proofs'][url])
        self.assertIn('attachment_read_error', n)
        self.assertIn('detail_proof', n)
        self.assertFalse(any(u.endswith('/107024') for u in calls))
        with tempfile.TemporaryDirectory() as tmp:
            path = history.write_bundle(bundle, Path(tmp))
            written = json.loads(path.read_text())
            self.assertNotIn('attachment_bytes', written['notices'][0])
            self.assertEqual(len(list((Path(tmp) / 'attachments').iterdir())), 1)
        self.assertEqual(history.summary(bundle)['collected'], 1)

    def test_board_history_bundle_keeps_rows_the_title_filter_set_aside(self):
        fetch = tp_fetch()
        bundle = history.collect('tp', '2020-01-01', '2026-11-14', max_pages=3, page_budget=20,
                                 fetch_factory=lambda c: fetch, checked_at=STAMP)
        index = bundle['listing']['row_index']
        self.assertEqual(len(index), bundle['listing']['rows'])
        self.assertEqual(sum(r['candidate'] for r in index), bundle['candidate_count'])

    def test_history_walk_collects_and_validates_with_shared_daily_steps(self):
        fetch = tp_fetch()
        bundle = history.collect('tp', '2020-01-01', '2026-11-14', max_pages=3, page_budget=20,
                                 fetch_factory=lambda c: fetch, checked_at=STAMP)
        self.assertEqual(bundle['kind'], history.KIND)
        self.assertGreaterEqual(bundle['candidate_count'], 1)
        self.assertEqual(len(bundle['notices']), bundle['candidate_count'], bundle['holds'])
        n = bundle['notices'][0]
        self.assertEqual(n['source_channel'], 'institution_board')
        # A notice from a history listing page fails the daily page-set check but passes the history one.
        self.assertEqual(boards.validate_notice(n, STAMP, boards.load_configs()['tp'], history_listing=True)['sha256'], n['sha256'])

    def test_listing_from_another_host_is_rejected_in_history_mode(self):
        config = boards.load_configs()['tp']
        self.assertFalse(boards._history_listing_ok('https://evil.example/tp-kr/bbs/i-151/list.do', config))

    def test_bundle_writes_text_json_and_attachment_files_separately(self):
        fetch = tp_fetch()
        bundle = history.collect('tp', '2020-01-01', '2026-11-14', max_pages=3, page_budget=20,
                                 fetch_factory=lambda c: fetch, checked_at=STAMP)
        with tempfile.TemporaryDirectory() as tmp:
            path = history.write_bundle(bundle, Path(tmp))
            data = json.loads(path.read_text())
            self.assertTrue(all('attachment_bytes' not in n for n in data['notices']))
            listing = data['notices'][0]['discovery_provenance']['listing']
            self.assertIn(listing['sha256'], data['listing_receipts'])
        self.assertEqual(history.summary(bundle)['collected'], len(bundle['notices']))

    def test_vc_only_and_outside_titles_are_not_history_candidates(self):
        base = {'relevant': True, 'title_scope': 'scope_unconfirmed'}
        self.assertTrue(history.history_candidate({**base, 'title': '2021년 국내 PE 블라인드 펀드 위탁운용사 선정 공고'}, 'tp'))
        self.assertFalse(history.history_candidate({**base, 'title_scope': 'vc_explicit', 'title': '2021년 VC 위탁운용사 선정'}, 'tp'))
        self.assertFalse(history.history_candidate({**base, 'relevant': False, 'title': '직원 채용 공고'}, 'tp'))

    def test_mixed_private_equity_title_reaches_body_review_but_venture_only_does_not(self):
        from services.lp.src.audit_lp_discovery_coverage import title_scope
        cases = [
            ('2025년도 대체투자(국내 사모투자펀드 및 벤처펀드) 위탁운용사 선정 공고', True),
            ('2021년도 대체투자(국내 벤처펀드 및 사모투자펀드) 위탁운용사 선정', True),
            ('2024년도 대체투자(국내 벤처펀드) 위탁운용사 선정계획', False),
            ('국내 사모투자신탁 및 벤처펀드 위탁운용사 선정 공고', False),
            ('해외 사모투자펀드 및 벤처펀드 위탁운용사 선정 공고', False),
        ]
        for title, expected in cases:
            row = {'title': title, 'relevant': True, 'title_scope': title_scope(title)[0]}
            for institution in ('cwma', 'tp'):
                with self.subTest(title=title, institution=institution):
                    self.assertEqual(history.history_candidate(row, institution), expected)

    def test_kdb_press_history_reads_the_press_board_and_keeps_only_the_named_program(self):
        from services.lp.tests.test_lp_board_adapters_banks import KDB_HTML
        rows = [{'ITR_NAC_ID_MNG_SNO': '163998', 'FST_ENR_DTM': '20200429090000',
                 'NAC_CONE_TTL': '산은·성장금융 2020년 성장지원펀드 18개 위탁운용사 최종 선정'},
                {'ITR_NAC_ID_MNG_SNO': '163444', 'FST_ENR_DTM': '20200302090000',
                 'NAC_CONE_TTL': '産銀 국내 최대 규모 소부장 전용펀드 운용사 선정'},
                {'ITR_NAC_ID_MNG_SNO': '141492', 'FST_ENR_DTM': '20190118090000',
                 'NAC_CONE_TTL': '산업은행·한국성장금융 2019년 성장지원펀드 출자사업 공고'}]
        page = json.dumps({'ITR_BLB_ID': 'SMR024', 'COMMON_HEAD': {'ERROR': False},
                           'HEADER_STD_WEB': {'TOT_PAG_ROW_CNT': '3'}, 'STDLIST_REC': rows}, ensure_ascii=False)
        detail = '<html><body>' + KDB_HTML.replace('900001', '163998').replace('STD119', 'SMR024').replace(
            '2026 남부권 지역성장지원펀드 위탁운용사 선정계획 공고', rows[0]['NAC_CONE_TTL']).replace(
            '2026-05-07', '2020-04-29') + '</body></html>'
        calls = []

        def fetch(url, referer=None):
            calls.append(url)
            if 'BOUBUF01R01' in url:
                return page.encode()
            if 'BOUBUF02N00' in url:
                return detail.encode()
            return b'not a real hwp'
        bundle = history.collect('kdb_press', '2020-01-01', '2020-12-31', max_pages=2, page_budget=10,
                                 max_notices=5, fetch_factory=lambda c: fetch, checked_at=STAMP,
                                 title_contains='성장지원펀드')
        self.assertEqual((bundle['institution_id'], bundle['channel'], bundle['candidate_count']), ('kdb', 'kdb_press', 1))
        notice, = bundle['notices']
        self.assertEqual((notice['source_id'], notice['date']), ('kdb:163998', '2020-04-29'))
        self.assertIn('SMR024', notice['url'])
        listings = [u for u in calls if 'BOUBUF01R01' in u]
        self.assertTrue(listings and all('SMR024' in u for u in listings))
        self.assertEqual([r['date'][:4] for r in bundle['listing']['row_index']], ['2020', '2020'])
        for fragment in (None, '', 'x' * 41):
            with self.assertRaises(ValueError):
                history.collect('kdb_press', '2020-01-01', '2020-12-31', fetch_factory=lambda c: fetch,
                                checked_at=STAMP, title_contains=fragment)

    def test_institution_without_board_adapter_is_refused(self):
        with self.assertRaises(ValueError):
            history.collect('kgrowth', '2020-01-01', '2026-11-14', fetch_factory=lambda c: None)

    def test_offline_review_turns_bundle_into_programs_without_db(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('review', Path(__file__).resolve().parents[3] / 'scripts/review_lp_history_bundles.py')
        review = importlib.util.module_from_spec(spec); spec.loader.exec_module(review)
        fetch = tp_fetch()
        bundle = history.collect('tp', '2020-01-01', '2026-11-14', max_pages=3, page_budget=20,
                                 fetch_factory=lambda c: fetch, checked_at=STAMP)
        with tempfile.TemporaryDirectory() as tmp:
            history.write_bundle(bundle, Path(tmp))
            _, notices = review.load(tmp)
        programs, by_inst, unlinked, _ = review.review(notices, STAMP)
        self.assertEqual(len(by_inst['tp']), 1)
        self.assertEqual(unlinked.get('tp', 0), 0)
        self.assertIn('| tp | 1 | 1 | 0 |', review.markdown(by_inst, unlinked, __import__('collections').Counter(), notices))

    def test_failed_detail_keeps_its_page_for_parser_fixes(self):
        fetch = tp_fetch(detail='<div>no detail table</div>')
        bundle = history.collect('tp', '2020-01-01', '2026-11-14', max_pages=3, page_budget=20,
                                 fetch_factory=lambda c: fetch, checked_at=STAMP)
        self.assertEqual(bundle['notices'], [])
        self.assertIn('no detail table', bundle['holds'][0]['detail_page'])


class KgrowthHistoryTests(unittest.TestCase):
    """성장금융: body once, then one public session (body → file) per attachment."""

    def run_collect(self, file_raw=b'%PDF-1.4 fake', attachment=True):
        from urllib.parse import parse_qs, urlsplit
        from services.lp.tests.test_audit_lp_official_inventory import growth
        from services.lp.tests.test_collect_lp_history_bodies import detail
        listing = {1: growth([('2', '1020', '2021년 PE 블라인드 펀드 위탁운용사 선정계획 공고', '2021-05-03')]),
                   2: growth([('1', '900', '오래된 공고', '2019-12-01')])}
        row = {'source_id': '1020', 'title': '2021년 PE 블라인드 펀드 위탁운용사 선정계획 공고', 'date': '2021-05-03'}
        page = detail(row, body='PE 블라인드 펀드 출자 공고 본문', attachment=attachment)

        def body_fetch(url, referer=None):
            if 'notice_view.asp' in url:
                return page
            return listing[int(parse_qs(urlsplit(url).query).get('page', ['1'])[0])].encode()

        sessions = []

        class FakeSession:
            def __init__(self, r):
                self.row, self.calls = r, []
                sessions.append(self)

            def __call__(self, url, kind):
                self.calls.append(kind)
                return {'raw': page if kind == 'body' else file_raw, 'set_cookie_seen': True}

        from services.lp.src import collect_lp_institution_history as h
        import services.lp.src.collect_lp_history_attachments as attach
        original = attach.read_attachment
        attach.read_attachment = lambda raw: {'text': '공고문 PE 블라인드'}
        try:
            bundle = h.collect_kgrowth('2020-01-01', '2022-12-31', max_pages=5, page_budget=20,
                                       body_fetch=body_fetch, session_factory=FakeSession, checked_at=STAMP)
        finally:
            attach.read_attachment = original
        return bundle, sessions

    def test_body_then_one_session_per_attachment(self):
        bundle, sessions = self.run_collect()
        self.assertEqual(len(bundle['notices']), 1, bundle['holds'])
        n = bundle['notices'][0]
        self.assertEqual((n['institution_id'], n['source_id'], n['date']), ('kgrowth', '1020', '2021-05-03'))
        self.assertEqual([s.calls for s in sessions], [['body', 'file']])
        self.assertEqual(len(n['attachment_hashes']), 1)

    def test_kgrowth_detail_bytes_survive_bundle_for_independent_replay(self):
        import base64
        import hashlib
        from services.lp.src.collect_lp_history_bodies import read_body
        bundle, _ = self.run_collect()
        with tempfile.TemporaryDirectory() as tmp:
            saved = json.loads(history.write_bundle(bundle, Path(tmp)).read_text())
        n = saved['notices'][0]
        proof = n['discovery_provenance']
        raw = base64.b64decode(proof['detail_response_base64'], validate=True)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), proof['detail_sha256'])
        replayed = read_body(n['source_id'], raw, 'kgrowth')
        self.assertTrue(all(n[k] == value for k, value in replayed.items()))
        self.assertNotIn('attachment_bytes', n)

    def test_blocked_file_is_held_not_stored(self):
        bundle, _ = self.run_collect(file_raw='비정상적인 접근입니다'.encode('cp949'))
        self.assertEqual(bundle['notices'][0]['attachment_hashes'], {})
        self.assertEqual(bundle['holds'][0]['stage'], 'history_attachment')


class HistoryNoticeStateTests(unittest.TestCase):
    """Imported history notices: no attachment bytes, every receipt re-checked each run."""

    def imported(self):
        from services.lp.src import lp_history_notices as hn
        fetch = tp_fetch()
        bundle = history.collect('tp', '2020-01-01', '2026-11-14', max_pages=3, page_budget=20,
                                 fetch_factory=lambda c: fetch, checked_at=STAMP)
        n = dict(bundle['notices'][0])
        n['attachment_bytes'] = {}
        n['history_import'] = hn.KIND
        return hn, n

    def test_valid_import_is_retained_and_marked(self):
        hn, n = self.imported()
        result = hn.update_catalog({}, {'notices': [n]}, '2026-11-15T00:00:00+00:00')
        self.assertEqual(len(result['history_notices']), 1)
        self.assertEqual(result['history_notice_holds'], [])
        again = hn.update_catalog(result, None, '2026-11-16T00:00:00+00:00')
        self.assertEqual(len(again['history_notices']), 1)

    def test_tampered_or_unmarked_or_byte_carrying_notices_are_held(self):
        hn, n = self.imported()
        bad_body = {**n, 'body': n['body'] + ' 변조'}
        unmarked = {k: v for k, v in n.items() if k != 'history_import'}
        with_bytes = {**n, 'attachment_bytes': {'x': 'eA=='}}
        result = hn.update_catalog({}, {'notices': [bad_body, unmarked, with_bytes]}, '2026-11-15T00:00:00+00:00')
        self.assertEqual(result['history_notices'], [])
        self.assertEqual(len(result['history_notice_holds']), 3)

    def test_merge_requires_the_reviewed_hash(self):
        from services.lp.src import build_lp_history_import as imp
        with tempfile.TemporaryDirectory() as tmp:
            collection, payload = Path(tmp) / 'c.json', Path(tmp) / 'i.json'
            collection.write_text(json.dumps({'notices': [], 'holds': []}))
            payload.write_bytes(json.dumps({'kind': 'lp_history_import_v1', 'notices': [{'url': 'u'}]}).encode())
            import hashlib
            digest = hashlib.sha256(payload.read_bytes()).hexdigest()
            with self.assertRaises(ValueError):
                imp.merge(collection, payload, '0' * 64)
            self.assertEqual(imp.merge(collection, payload, digest), 1)
            self.assertEqual(json.loads(collection.read_text())['history_import']['sha256'], digest)


if __name__ == '__main__':
    unittest.main()
