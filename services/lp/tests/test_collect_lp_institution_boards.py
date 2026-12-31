import base64
import copy
import io
import unittest
import zipfile
from urllib.error import HTTPError
from unittest.mock import patch, Mock
from urllib.parse import parse_qs, urlsplit
from services.lp.src import collect_lp_institution_boards as boards
from services.lp.src.lp_notice_publication import publish_basic_notices
from services.lp.tests.test_lp_board_adapters_pensions import TP_LIST, TP_DETAIL, TP_URL

STAMP = '2026-10-20T06:00:00+00:00'


class EifOcioReportMergeTests(unittest.TestCase):
    def setUp(self):
        self.primary = {'checked_at': STAMP, 'notices': [{'institution_id': 'moel_eif', 'url': 'native'}],
                        'holds': [{'institution_id': 'other'}], 'coverage': {'moel_eif': {}}}
        self.eif = {'checked_at': '2026-10-20T06:05:00+00:00',
                    'notices': [{'institution_id': 'moel_eif', 'channel_id': 'moel_eif_ocio', 'url': 'ocio'}],
                    'holds': [], 'coverage': {'moel_eif_ocio': {'detail_count': 1}},
                    'retry_history': [{'institution_id': 'moel_eif_ocio'}]}

    def test_both_sources_and_original_errors_are_preserved(self):
        merged = boards.merge_eif_ocio_report(self.primary, self.eif)
        self.assertEqual(merged['checked_at'], self.eif['checked_at'])
        self.assertEqual([n['url'] for n in merged['notices']], ['native', 'ocio'])
        self.assertEqual(merged['holds'], self.primary['holds'])
        self.assertEqual(set(merged['coverage']), {'moel_eif', 'moel_eif_ocio'})
        self.assertEqual(merged['retry_history'], self.eif['retry_history'])
        self.assertEqual(len(self.primary['notices']), 1)

    def test_missing_secondary_report_marks_only_its_channel(self):
        merged = boards.merge_eif_ocio_report(self.primary, None)
        self.assertEqual(merged['notices'], self.primary['notices'])
        self.assertEqual(merged['coverage'], self.primary['coverage'])
        self.assertEqual(merged['holds'][-1]['channel_id'], 'moel_eif_ocio')
        self.assertEqual(merged['holds'][-1]['stage'], 'institution_listing')

    def test_rejects_misattributed_or_duplicate_secondary_reports(self):
        bad = {**self.eif, 'notices': self.primary['notices']}
        with self.assertRaisesRegex(ValueError, 'unexpected source'):
            boards.merge_eif_ocio_report(self.primary, bad)
        merged = boards.merge_eif_ocio_report(self.primary, self.eif)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            boards.merge_eif_ocio_report(merged, self.eif)


class InstitutionCollectionTests(unittest.TestCase):
    def test_terminal_templates_with_reused_notice_titles_skip_fetch_but_preserve_both_archive_versions(self):
        from services.lp.tests.test_lp_board_adapters_banks import IBK_LIST,IBK_HTML
        from services.lp.src.lp_notice_publication import _texts
        name='붙임2. 펀드 운용사 선정(재공고) 제출서류 및 서식(한글양식).hwp'
        archived='선정 공고 제출자료 작성 예시\n국내 PE 블라인드 펀드 9,000억원, 9개사, 2026.10.30 제출'
        for version in (1,2):
            with self.subTest(version=version):
                config={**boards.load_configs()['ibk'],'pages':1,'search_terms':['펀드']}
                if version==2:config['attachment_extraction_version']=2
                detail=IBK_HTML.replace('선정 공고.pdf',name)
                calls=[]
                def fetch(url,referer=None):
                    calls.append(url)
                    self.assertNotIn('/common/download.ibk',url)
                    return ('<html>'+(detail if 'noticeDetailCyber' in url else IBK_LIST)+'</html>').encode()
                report=boards.collect({'ibk':config},lambda c:fetch,checked_at=STAMP)
                self.assertEqual(report['holds'],[]);self.assertEqual(len(calls),2)
                n=report['notices'][0];self.assertEqual(n['attachment_bytes'],{})
                url=n['attachments'][0]['url'];raw=b'previously archived submission template'
                n['attachment_bytes'][url]=base64.b64encode(raw).decode()
                n['attachment_hashes'][url]=boards.digest(raw)
                n['attachment_texts'][url]=archived
                previous=copy.deepcopy(n)
                with patch.object(boards,'extract_attachment',return_value={'format':'hwp','text':archived}):
                    self.assertEqual(boards.validate_notice(n,STAMP,config),previous)
                self.assertEqual(_texts(n),[n['body']])
                self.assertEqual(n,previous)

    def collect(self, title=None):
        config = boards.load_configs()['tp']
        detail = TP_DETAIL.replace('선정 공고.zip', '제안서 양식.zip')
        listing = TP_LIST
        if title:
            from services.lp.tests.test_lp_board_adapters_pensions import TP_TITLE
            listing, detail = [s.replace(TP_TITLE, title) for s in (listing, detail)]
        listing, detail = ['<html>'+s+'</html>' for s in (listing, detail)]
        def fetch(url, referer=None):
            return (detail if 'detail.do?' in url else listing).encode()
        return boards.collect({'tp': config}, fetch_factory=lambda c: fetch, checked_at=STAMP)

    def test_ibk_generic_commitment_title_is_discovered_without_pe_approval(self):
        from services.lp.tests.test_lp_board_adapters_banks import IBK_LIST, IBK_HTML
        config = boards.load_configs()['ibk']
        self.assertIn('출자', config['search_terms'])
        old = '2026 IBK 동행펀드 선정계획 공고'
        for title in ('2026년도 출자사업 공고', '2026년도 출자사업 서류심사 결과'):
            calls = []
            html = IBK_HTML.replace(old, title)
            html = html[:html.index('<tr><td class="down_flie">')] + '</tbody></table></div>'
            def fetch(url, referer=None):
                calls.append(url)
                return ('<html>' + (html if 'noticeDetailCyber' in url else IBK_LIST.replace(old,title)) + '</html>').encode()
            result = boards.collect({'ibk': config}, fetch_factory=lambda c: fetch, checked_at=STAMP)
            self.assertEqual(result['holds'], [])
            self.assertEqual(len(result['notices']), 1)
            self.assertEqual(result['notices'][0]['title'], title)
            self.assertEqual(len([u for u in calls if 'noticeDetailCyber' in u]), 1)
            programs, _ = publish_basic_notices({'programs': [], 'institution_notices': result['notices']}, [], STAMP)
            self.assertEqual(programs, [])

    def test_notice_labelled_forms_are_not_downloaded_and_old_proofs_still_replay(self):
        from services.lp.tests.test_lp_board_adapters_banks import IBK_LIST, IBK_HTML
        config = {**boards.load_configs()['ibk'], 'pages':1, 'search_terms':['펀드']}
        detail = IBK_HTML.replace('선정 공고.pdf','(공고)제안서 양식.hwp')
        calls = []
        def fetch(url, referer=None):
            calls.append(url)
            self.assertNotIn('/common/download.ibk',url)
            return ('<html>'+(detail if 'noticeDetailCyber' in url else IBK_LIST)+'</html>').encode()
        result = boards.collect({'ibk':config}, lambda c: fetch, checked_at=STAMP)
        self.assertEqual(result['holds'],[])
        self.assertEqual(len(calls),2)
        n=result['notices'][0]
        self.assertEqual(len(n['attachments']),1)
        self.assertEqual(n['attachment_bytes'],{})
        # Retained pre-policy forms remain reproducible evidence. They are
        # excluded from public facts separately, without rewriting the archive.
        url=n['attachments'][0]['url']; raw=b'archived form bytes'
        n['attachment_bytes'][url]=base64.b64encode(raw).decode()
        n['attachment_hashes'][url]=boards.digest(raw)
        n['attachment_texts'][url]='archived proposal form text'
        before=copy.deepcopy(n)
        with patch.object(boards,'extract_attachment',return_value={'format':'hwp','text':n['attachment_texts'][url]}):
            self.assertEqual(boards.validate_notice(n,STAMP,config),before)
        self.assertEqual(n,before)

    def test_kfinco_closed_rows_never_requested_or_retained_as_fresh_evidence(self):
        import json
        from services.lp.tests.test_lp_board_adapter_kfinco import row,listing,detail,public
        config=boards.load_configs()['kfinco']
        opened=[row('NT20990101'+str(i).zfill(6)) for i in range(3)]
        closed={**row('NT20990202020202'),'closed':1,'ntTitle':'PRIVATE','ntContent':'PRIVATE'}
        calls=[]
        def fetch(url,referer=None):
            calls.append(url)
            if '/api/pr/notice/list' in url:return listing(opened+[closed]).encode()
            match=next((r for r in opened if public(r['ntCode'])==url),None)
            self.assertIsNotNone(match,'Closed detail must never be requested')
            return detail(match).encode()
        original={'checked_at':STAMP,'notices':[],'coverage':{'kfinco':{}},
                  'holds':[{'institution_id':'kfinco','stage':'institution_listing','error':'prior restriction'}]}
        result=boards.retry_failed_sources(original,{'kfinco':config},lambda c:fetch,checked_at=STAMP)
        self.assertEqual(len(result['notices']),3)
        self.assertEqual(len(result['holds']),1)
        self.assertEqual(result['holds'][0]['stage'],'institution_restricted')
        self.assertNotIn('PRIVATE',json.dumps(result))
        self.assertNotIn(public(closed['ntCode']),calls)
        self.assertEqual(result['coverage']['kfinco']['listing_pages'][0]['raw_count'],4)
        for notice in result['notices']:
            self.assertEqual(boards.validate_notice(notice,STAMP,config),notice)
        self.assertEqual(original['holds'][0]['stage'],'institution_listing')
        factory=Mock()
        self.assertIs(boards.retry_failed_sources(result,{'kfinco':config},factory),result)
        factory.assert_not_called()

    def test_kfinco_all_closed_and_closing_between_listing_and_detail(self):
        import json
        from services.lp.tests.test_lp_board_adapter_kfinco import row,listing,detail
        config=boards.load_configs()['kfinco']
        closed={**row(),'closed':1,'ntTitle':'PRIVATE','ntContent':'PRIVATE'}
        fetch=Mock(return_value=listing([closed]).encode())
        result=boards.collect({'kfinco':config},lambda c:fetch,checked_at=STAMP)
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(result['notices'],[])
        self.assertEqual(result['holds'][0]['stage'],'institution_restricted')
        self.assertEqual(result['coverage']['kfinco']['listing_pages'][0]['raw_count'],1)
        def changed_fetch(url,referer=None):
            return (listing([row()]) if '/api/pr/notice/list' in url else detail(closed)).encode()
        changed=boards.collect({'kfinco':config},lambda c:changed_fetch,checked_at=STAMP)
        self.assertEqual(changed['notices'],[])
        self.assertEqual(changed['holds'][0]['stage'],'institution_restricted')
        self.assertNotIn('PRIVATE',json.dumps(changed))
        self.assertNotIn('retry_history',changed)

    def test_observed_official_maintenance_is_retained_without_repeated_searches(self):
        config = boards.load_configs()['kamco']
        fetch = Mock(side_effect=HTTPError('https://www.kamco.or.kr/error/system_work.html', 404, 'Not found', {}, None))
        factory = Mock(return_value=fetch)
        result = boards.collect({'kamco': config}, fetch_factory=factory, checked_at=STAMP)
        fetch.assert_called_once()
        factory.assert_called_once()
        self.assertEqual(result['notices'], [])
        self.assertEqual(result['holds'][0]['failure_kind'], 'official_maintenance')
        self.assertEqual(result['holds'][0]['http_status'], 404)
        self.assertNotIn('retry_history', result)

    def test_kamco_discovers_generic_fund_manager_titles_and_deduplicates_searches(self):
        from services.lp.tests.test_lp_board_adapter_kamco import L, H
        config = boards.load_configs()['kamco']
        titles = ['소규모 구조조정 펀드 운용사 선정계획 공고',
                  '기업지원펀드 제안서 요청 공고']
        ids = ['765432', '765433']
        calls = []
        def fetch(url, referer=None):
            calls.append(url)
            params = parse_qs(urlsplit(url).query)
            if urlsplit(url).path.endswith('/view.do'):
                index = ids.index(params['bIdx'][0])
                detail = H.split('<tr><td colspan="4" class="grey-box">')[0]+'</tbody></table></html>'
                return detail.replace('987654', ids[index]).replace('기업지원 PDF 모집', titles[index]).replace(
                    'Private Debt Fund 모집입니다.',
                    '선정대상: 국내 블라인드 PEF 펀드 운용사 모집').replace(
                    '2026-09-10', '2026-10-19').encode()
            word = params['searchTxt'][0]
            template = L.replace('value="PEF"', 'value="'+word+'"').replace('1 / 2', '1 / 1')
            row = template.split('<tr>')[1].split('</tr>')[0]
            found = ''.join('<tr>'+row.replace('987654', ident).replace('펀드 모집', title).replace(
                '2026-09-10', '2026-10-19')+'</tr>' for ident, title in zip(ids, titles) if word in title)
            if not found:
                found = '<tr><td>등록된 게시물이 없습니다.</td></tr>'
                template = template.replace('<table>', '<table class="board-table">').replace(
                    '<ul>', '<ul><li class="board-page-list">전체 0건</li>')
            start, end = template.index('<tbody>')+len('<tbody>'), template.index('</tbody>')
            return (template[:start]+found+template[end:]).encode()
        result = boards.collect({'kamco': config}, fetch_factory=lambda c:fetch, checked_at=STAMP)
        self.assertEqual(result['holds'], [])
        self.assertEqual({n['title'] for n in result['notices']}, set(titles))
        details = [u for u in calls if urlsplit(u).path.endswith('/view.do')]
        self.assertEqual(len(details), len(ids))
        for notice in result['notices']:
            self.assertEqual(boards.validate_notice(notice, STAMP), notice)
        programs, holds = publish_basic_notices({'programs': [], 'institution_notices':result['notices']}, [], STAMP)
        self.assertEqual(len(programs), 2)
        self.assertEqual(holds, [])

    def test_failed_issuer_is_retried_with_independently_validated_evidence(self):
        config = boards.load_configs()['tp']
        original = {'checked_at': STAMP, 'notices': [], 'coverage': {'tp': {}},
                    'holds': [{'institution_id': 'tp', 'stage': 'institution_listing', 'error': 'bad temporary page'}]}
        detail = TP_DETAIL.replace('선정 공고.zip', '제안서 양식.zip')
        def fetch(url, referer=None):
            return ('<html>' + (detail if 'detail.do?' in url else TP_LIST) + '</html>').encode()
        result = boards.retry_failed_sources(original, {'tp': config}, lambda c: fetch, checked_at=STAMP)
        self.assertFalse(result['holds'])
        self.assertEqual(len(result['notices']), 1)
        self.assertEqual(boards.validate_notice(result['notices'][0], STAMP), result['notices'][0])
        self.assertEqual(result['retry_history'][0]['previous_holds'], original['holds'])
        self.assertNotIn('retry_history', original)

    def test_repeated_issuer_failure_remains_visible_without_recursive_retries(self):
        config = boards.load_configs()['tp']
        original = {'checked_at': STAMP, 'notices': [], 'coverage': {'tp': {}},
                    'holds': [{'institution_id': 'tp', 'stage': 'institution_listing', 'error': 'first error'}]}
        def fetch(url, referer=None):
            raise HTTPError(url, 404, 'Missing', {}, None)
        factory = Mock(return_value=fetch)
        result = boards.retry_failed_sources(original, {'tp': config}, factory, checked_at=STAMP)
        factory.assert_called_once()
        self.assertTrue(result['holds'])
        self.assertTrue(all(h['stage'] == 'institution_listing' for h in result['holds']))
        self.assertEqual(result['notices'], [])
        self.assertEqual(len(result['retry_history']), 1)

    def test_retry_budget_does_not_expand_across_a_widespread_outage(self):
        ids = ['tp', 'cu', 'pck_pension']
        configs = {i: boards.load_configs()[i] for i in ids}
        original = {'checked_at': STAMP, 'notices': [], 'coverage': {i: {} for i in ids},
                    'holds': [{'institution_id': i, 'stage': 'institution_listing', 'error': 'offline'} for i in ids]}
        result = {'checked_at': STAMP, 'notices': [], 'coverage': {i: {} for i in ids[:2]}, 'holds': []}
        with patch.object(boards, 'collect', return_value=result) as retry:
            recovered = boards.retry_failed_sources(original, configs, checked_at=STAMP)
        self.assertEqual(list(retry.call_args.args[0]), ids[:2])
        self.assertFalse(retry.call_args.kwargs['retry_failures'])
        self.assertEqual([h['institution_id'] for h in recovered['holds']], ['pck_pension'])
        self.assertEqual(len(recovered['retry_history']), 2)

    def test_discovery_replays_actual_listing_and_detail_without_fixed_ids(self):
        report = self.collect()
        self.assertFalse(report['holds'])
        self.assertEqual(len(report['notices']), 1)
        notice = report['notices'][0]
        self.assertEqual(notice['date'], '2023-07-24')
        self.assertEqual(boards.validate_notice(notice, STAMP), notice)
        programs, holds = publish_basic_notices({'programs': [], 'institution_notices': report['notices']}, [], STAMP)
        self.assertEqual(len(programs), 1)
        self.assertIn('-2023-', programs[0]['id'])
        self.assertEqual(programs[0]['status'], '접수 마감')
        again, _ = publish_basic_notices({'programs': programs, 'institution_notices': report['notices']}, [], STAMP)
        self.assertEqual([p['id'] for p in programs], [p['id'] for p in again])

    def test_tp_title_search_survives_official_100_row_server_error(self):
        # Observed 2026-10-22: title search + pageItm=100 returned HTTP500;
        # the same official title search with pageItm=10 returned valid rows.
        config = boards.load_configs()['tp']
        calls = []
        detail = TP_DETAIL.replace('선정 공고.zip', '제안서 양식.zip')
        def fetch(url, referer=None):
            calls.append(url)
            if 'list.do?' in url:
                query = parse_qs(urlsplit(url).query)
                self.assertEqual(query['searchCondition'], ['1'])
                self.assertEqual(query['searchKeyword'], ['위탁운용사'])
                if int(query['pageItm'][0]) > 10:
                    raise HTTPError(url, 500, 'Internal Server Error', {}, None)
            return ('<html>'+(detail if 'detail.do?' in url else TP_LIST)+'</html>').encode()
        report = boards.collect({'tp': config}, fetch_factory=lambda c: fetch, checked_at=STAMP)
        self.assertFalse(report['holds'])
        self.assertEqual(len(report['notices']), 1)
        self.assertEqual(boards.validate_notice(report['notices'][0], STAMP), report['notices'][0])
        self.assertTrue(any('detail.do?' in url for url in calls))

    def test_tp_page_size_migration_retains_verified_history_without_false_errors(self):
        incoming = self.collect()
        previous = copy.deepcopy(incoming['notices'][0])
        listing = previous['discovery_provenance']['listing']
        listing['url'] = listing['url'].replace('pageItm=10&', 'pageItm=100&')
        self.assertEqual(boards.validate_notice(previous, STAMP), previous)
        merged = boards.update_catalog({'institution_notices': [previous]}, incoming, STAMP)
        self.assertFalse(merged['institution_collection_holds'])
        self.assertEqual(len(merged['institution_notices']), 1)
        self.assertIn('pageItm=10&', merged['institution_notices'][0]['discovery_provenance']['listing']['url'])
        for old,new in [('searchCondition=1','searchCondition=2'), ('searchKeyword=','searchKeyword=forged'), ('pageItm=100','pageItm=999'),
                        ('pageIndex=1','pageIndex=999'), ('www.tp.or.kr','evil.example')]:
            forged = copy.deepcopy(previous)
            forged['discovery_provenance']['listing']['url'] = listing['url'].replace(old,new)
            with self.subTest(replacement=new), self.assertRaises(ValueError):
                boards.validate_notice(forged, STAMP)
        forged = copy.deepcopy(previous)
        forged['discovery_provenance']['listing']['html'] += 'modified'
        with self.assertRaises(ValueError):boards.validate_notice(forged, STAMP)

    def test_forged_detail_listing_date_host_or_future_receipt_fails(self):
        original = self.collect()['notices'][0]
        mutations = [lambda n: n.update(body='국내 PE 블라인드 위조 본문'),
                     lambda n: n.update(date='2026-01-01'),
                     lambda n: n.update(url=n['url'].replace('tp.or.kr', 'other.example')),
                     lambda n: n.update(checked_at='2026-10-21T00:00:00+00:00'),
                     lambda n: n['discovery_provenance']['listing'].update(html='<html>forged</html>')]
        for mutate in mutations:
            n = copy.deepcopy(original)
            mutate(n)
            with self.assertRaises((ValueError, KeyError)):
                boards.validate_notice(n, STAMP)

    def test_missing_or_invalid_source_does_not_erase_verified_archive(self):
        report = self.collect()
        current = boards.update_catalog({}, report, STAMP)
        bad = copy.deepcopy(report)
        bad['notices'][0]['body'] = 'forged'
        data = boards.update_catalog(current, bad, STAMP)
        self.assertEqual(data['institution_notices'], current['institution_notices'])
        self.assertTrue(data['institution_collection_holds'])
        self.assertEqual(boards.update_catalog(current, None, STAMP)['institution_notices'], current['institution_notices'])

    def test_a_runner_without_ocr_keeps_the_stored_notice_as_unread(self):
        report = self.collect()
        current = boards.update_catalog({}, report, STAMP)
        with patch.object(boards, 'validate_notice', side_effect=boards.OcrUnavailable('local OCR requires macOS Vision')):
            data = boards.update_catalog(current, report, STAMP)
        self.assertEqual(data['institution_notices'], current['institution_notices'])
        stages = {h['stage'] for h in data['institution_collection_holds']}
        self.assertEqual(stages, {'institution_unread'})
        # A new scanned notice that was never stored is held, not invented.
        with patch.object(boards, 'validate_notice', side_effect=boards.OcrUnavailable('x')):
            fresh = boards.update_catalog({}, report, STAMP)
        self.assertEqual(fresh['institution_notices'], [])

    def test_a_stand_in_never_calls_boards_that_declined_and_keeps_what_they_stored(self):
        configs = boards.load_configs()
        self.assertLessEqual(boards.STAND_IN_SKIPS, set(configs))
        self.assertIn('ibk', boards.STAND_IN_SKIPS)                         # no answer to the check, undecided
        called = []
        def collector(given):
            called.extend(given)
            return {'checked_at': STAMP, 'notices': [], 'holds': [], 'coverage': {}}
        result = boards.collect_as_stand_in(configs, collector)
        self.assertEqual(set(called), set(configs) - boards.STAND_IN_SKIPS)
        self.assertEqual({h.get('channel_id', h['institution_id']) for h in result['holds']}, set(boards.STAND_IN_SKIPS))
        self.assertTrue(all(h['error'].startswith('못 읽음') for h in result['holds']))
        current = boards.update_catalog({}, self.collect(), STAMP)          # a stored 'tp' notice
        self.assertTrue(current['institution_notices'])
        self.assertEqual(boards.update_catalog(current, result, STAMP)['institution_notices'],
                         current['institution_notices'])

    def test_a_scan_is_not_read_without_the_mac_reader(self):
        scan = b'%PDF-1.4 scan'
        with patch.object(boards, 'extract_attachment', return_value={'format': 'pdf', 'text': ''}), \
                patch('platform.system', return_value='Linux'):
            with self.assertRaises(boards.OcrUnavailable):
                boards._document_text(scan, 2)

    def test_attachments_must_be_observed_and_reproducible_from_bytes(self):
        n = self.collect()['notices'][0]
        url = n['attachments'][0]['url']
        n['attachment_hashes'][url] = '0'*64
        n['attachment_bytes'][url] = base64.b64encode(b'fake').decode()
        with self.assertRaises(ValueError):
            boards.validate_notice(n, STAMP)
        n['attachment_hashes'] = {}
        with self.assertRaises(ValueError):
            boards.validate_notice(n, STAMP)

    def test_vc_only_notice_cannot_use_historical_pe_references(self):
        report = self.collect('2023년 사학연금 국내 VC 블라인드펀드 위탁운용사 선정 공고')
        programs, _ = publish_basic_notices({'programs': [], 'institution_notices': report['notices']}, [], STAMP)
        self.assertFalse(programs)

    def test_malformed_response_is_failure_and_valid_empty_is_zero(self):
        config = boards.load_configs()['tp']
        for html, expect in [('<html>error</html>', True), ('<html><form id="frmBbs"><div class="no-data">공지사항 데이터가 없습니다.</div></form></html>', False)]:
            report = boards.collect({'tp': config}, lambda c: lambda *args: html.encode(), STAMP)
            self.assertEqual(bool(report['holds']), expect)
            self.assertFalse(report['notices'])

    def test_zip_forms_are_not_offering_documents(self):
        self.assertTrue(boards.is_form('2-2. 제안서(한글).hwp'))
        self.assertTrue(boards.is_form('제안서_액셀.xlsx'))
        self.assertFalse(boards.is_form('1. 공고문 및 제출서류 안내.pdf'))
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('제안서 양식.hwp', 'fake')
        with self.assertRaisesRegex(ValueError, 'no readable labelled offering'):
            boards.attachment_text(output.getvalue(), '선정 공고.zip')

    def test_source_failure_is_reported_with_institution(self):
        config = boards.load_configs()['tp']
        def fail(*args):
            raise TimeoutError('offline')
        report = boards.collect({'tp':config},lambda c:fail,STAMP)
        self.assertEqual(report['holds'][0]['institution_id'],'tp')
        self.assertEqual(report['holds'][0]['stage'],'institution_listing')
        self.assertEqual(report['coverage']['tp']['detail_count'],0)


if __name__ == '__main__':
    unittest.main()
