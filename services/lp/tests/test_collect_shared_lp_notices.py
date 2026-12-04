import unittest
import ssl
import subprocess
from http.client import IncompleteRead
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from unittest.mock import patch
from services.lp.src import collect_shared_lp_notices as shared
from services.lp.src.collect_shared_lp_notices import (
    collect, parse_listing, parse_detail, match_issuer, classify_scope, valid_date,
)

KVCA='https://www.kvca.or.kr/Program/invest/list.html?a_cd=8&page=1'
KOFIA='https://www.kofia.or.kr/brd/m_212/list.do'

class SharedCollectionTests(unittest.TestCase):
    def setUp(self):
        # Workflow tests must remain offline even when the retry step has a token.
        token = patch.dict(shared.os.environ, {'LP_SOURCE_WORKER_TOKEN': ''})
        token.start(); self.addCleanup(token.stop)

    def test_second_typed_short_read_recovers_in_seoul_inside_existing_budget(self):
        root=shared.CHANNELS['kofia_17'];complete=b'<html>verified listing</html>'
        budget=shared._FetchRetryBudget(('kofia_17',));budget.channel='kofia_17'
        with patch.dict(shared.os.environ, {'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
             patch.object(shared,'_fetch_bytes_once',side_effect=shared.IncompleteHTML('short')) as initial, \
             patch.object(shared,'_fetch_bytes_curl',side_effect=shared.IncompleteHTML('short')) as http10, \
             patch.object(shared,'fetch_kofia_listing',return_value=complete) as seoul, patch.object(shared.time,'sleep'):
            page2=root+'?page=2&srchFr=&srchTo=&srchWord=&srchTp=&multi_itm_seq=0&itm_seq_1=0&itm_seq_2=0&company_cd=&company_nm='
            self.assertEqual(shared.fetch_bytes(root,html_kind='listing',retry_budget=budget),complete)
            self.assertEqual(shared.fetch_bytes(page2,html_kind='listing',retry_budget=budget),complete)
        self.assertEqual((initial.call_count,http10.call_count,seoul.call_count),(1,1,2))
        self.assertEqual(budget.remaining,2)
        self.assertEqual([e['regional_recovery'] for e in budget.events],[False,False,True,True])
        self.assertTrue(budget.events[1]['framing_recovery'])
        self.assertFalse(budget.events[2]['framing_recovery'])
        self.assertEqual(budget.events[2]['attempt'],3)
        self.assertNotIn('test-token',str(budget.events))

    def test_healthy_and_non_short_read_failures_do_not_select_seoul(self):
        root=shared.CHANNELS['kofia_17']
        for error in (None,ssl.SSLError('TLS'),subprocess.CalledProcessError(22,['curl']),HTTPError(root,404,'nf',{},None)):
            budget=shared._FetchRetryBudget(('kofia_17',));budget.channel='kofia_17'
            with self.subTest(error=error), patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
                 patch.object(shared,'fetch_kofia_listing') as seoul, patch.object(shared,'fetch_kofia') as block, \
                 patch.object(shared,'_fetch_bytes_once',side_effect=error,return_value=b'<html>complete</html>'), \
                 patch.object(shared.time,'sleep'):
                if error:
                    with self.assertRaises(type(error)):shared.fetch_bytes(root,html_kind='listing',retry_budget=budget)
                else:shared.fetch_bytes(root,html_kind='listing',retry_budget=budget)
                seoul.assert_not_called();block.assert_not_called()

    def test_seoul_never_bypasses_exhausted_budget_or_http10_tls_failure(self):
        root=shared.CHANNELS['kofia_17']
        for remaining,error in [(0,shared.IncompleteHTML('short')),(1,shared.IncompleteHTML('short')),(4,ssl.SSLError('TLS'))]:
            budget=shared._FetchRetryBudget(('kofia_17',));budget.channel='kofia_17';budget.remaining=remaining
            with self.subTest(remaining=remaining), patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
                 patch.object(shared,'_fetch_bytes_once',side_effect=shared.IncompleteHTML('short')), \
                 patch.object(shared,'_fetch_bytes_curl',side_effect=error), \
                 patch.object(shared,'fetch_kofia_listing') as seoul,patch.object(shared.time,'sleep'):
                with self.assertRaises(Exception):shared.fetch_bytes(root,html_kind='listing',retry_budget=budget)
                seoul.assert_not_called()
                self.assertGreaterEqual(budget.remaining,0)

    def test_partial_regional_html_is_held_without_repeated_regional_attempt(self):
        root=shared.CHANNELS['kofia_17'];budget=shared._FetchRetryBudget(('kofia_17',));budget.channel='kofia_17'
        with patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
             patch.object(shared,'_fetch_bytes_once',side_effect=shared.IncompleteHTML('short')), \
             patch.object(shared,'_fetch_bytes_curl',side_effect=shared.IncompleteHTML('short')), \
             patch.object(shared,'fetch_kofia_listing',return_value=b'<html>partial') as seoul,patch.object(shared.time,'sleep'):
            with self.assertRaises(shared.IncompleteHTML):shared.fetch_bytes(root,html_kind='listing',retry_budget=budget)
        self.assertEqual(seoul.call_count,1)
        self.assertEqual(budget.events[-1]['stop_reason'],'regional_failed')
        self.assertFalse(budget.kofia17_regional)

    def test_other_board_short_read_never_selects_seoul(self):
        budget=shared._FetchRetryBudget(('kofia_212',));budget.channel='kofia_212'
        with patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
             patch.object(shared,'_fetch_bytes_once',side_effect=shared.IncompleteHTML('short')), \
             patch.object(shared,'fetch_kofia_listing') as seoul,patch.object(shared.time,'sleep'):
            with self.assertRaises(shared.IncompleteHTML):shared.fetch_bytes(KOFIA,html_kind='listing',retry_budget=budget)
        seoul.assert_not_called()

    def test_kofia_runner_block_reads_seoul_once_then_rest_of_run(self):
        # B-8b: an observed time-out/refusal moves this and later KOFIA reads to Seoul.
        detail='https://www.kofia.or.kr/brd/m_212/view.do?seq=27'
        attachment='https://www.kofia.or.kr/brd/m_212/down.do?seq=27&file_seq=1'
        for error in (TimeoutError('timed out'),URLError(TimeoutError('timed out')),URLError('timed out'),
                      subprocess.CalledProcessError(28,['curl']),subprocess.CalledProcessError(7,['curl']),
                      ConnectionRefusedError('refused')):
            budget=shared._FetchRetryBudget(('kofia_212',));budget.channel='kofia_212'
            with self.subTest(error=error), patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
                 patch.object(shared,'_fetch_bytes_once',side_effect=error) as runner, \
                 patch.object(shared,'fetch_kofia',side_effect=[b'<html>list</html>',b'<html>detail</html>',b'%PDF-1.7']) as seoul, \
                 patch.object(shared.time,'sleep') as sleep:
                self.assertEqual(shared.fetch_bytes(KOFIA,html_kind='listing',retry_budget=budget),b'<html>list</html>')
                self.assertEqual(shared.fetch_bytes(detail,html_kind='detail',retry_budget=budget),b'<html>detail</html>')
                self.assertEqual(shared.fetch_bytes(attachment,detail,retry_budget=budget),b'%PDF-1.7')
            self.assertEqual(runner.call_count,1);sleep.assert_not_called()
            self.assertEqual([c.args for c in seoul.call_args_list],
                             [(KOFIA,None,'test-token'),(detail,None,'test-token'),(attachment,detail,'test-token')])
            self.assertEqual(budget.remaining,4)
            self.assertEqual(budget.events[0]['stop_reason'],'runner_block')
            self.assertTrue(all(e['runner_block_recovery'] and e['regional_recovery'] for e in budget.events[1:]))
            self.assertNotIn('test-token',str(budget.events))

    def test_kofia_runner_block_needs_token_budget_and_board_route(self):
        cases=[('',KOFIA,True),('test-token','https://www.kofia.or.kr/brd/m_95/view.do?seq=1',True),
               ('test-token',KOFIA,False)]
        for token,url,with_budget in cases:
            budget=shared._FetchRetryBudget(('kofia_212',)) if with_budget else None
            if budget:budget.channel='kofia_212'
            with self.subTest(token=token,url=url), patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':token}), \
                 patch.object(shared,'_fetch_bytes_once',side_effect=TimeoutError('timed out')), \
                 patch.object(shared,'fetch_kofia') as seoul,patch.object(shared.time,'sleep'):
                with self.assertRaises(TimeoutError):shared.fetch_bytes(url,html_kind='listing',retry_budget=budget)
                seoul.assert_not_called()

    def test_kofia_seoul_failure_or_partial_html_is_held_without_runner_retry(self):
        for result in (ValueError('regional KOFIA source unavailable HTTP 502'),b'<html>partial'):
            budget=shared._FetchRetryBudget(('kofia_212',));budget.channel='kofia_212'
            with self.subTest(result=result), patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
                 patch.object(shared,'_fetch_bytes_once',side_effect=TimeoutError('timed out')) as runner, \
                 patch.object(shared,'fetch_kofia',side_effect=[result]) as seoul,patch.object(shared.time,'sleep'):
                with self.assertRaises(Exception):shared.fetch_bytes(KOFIA,html_kind='listing',retry_budget=budget)
            self.assertEqual((runner.call_count,seoul.call_count),(1,1))
            self.assertEqual(budget.events[-1]['stop_reason'],'regional_failed')

    def test_kofia_seoul_referer_is_dropped_when_not_an_allowed_route(self):
        budget=shared._FetchRetryBudget(('kofia_212',));budget.channel='kofia_212';budget.kofia_blocked=True
        url='https://www.kofia.or.kr/brd/m_212/down.do?seq=1'
        with patch.dict(shared.os.environ,{'LP_SOURCE_WORKER_TOKEN':'test-token'}), \
             patch.object(shared,'fetch_kofia',return_value=b'%PDF') as seoul:
            shared.fetch_bytes(url,'https://evil.example/',retry_budget=budget)
        self.assertEqual(seoul.call_args.args,(url,None,'test-token'))

    def test_kofia17_listing_prefers_identity_curl_without_urllib(self):
        complete=b'<html><table><tr><td><a href="view.do?seq=987">verified</a></td></tr></table></html>'
        with patch.object(shared,'_fetch_bytes_urllib') as urllib, patch.object(shared.subprocess,'run',return_value=SimpleNamespace(stdout=complete)) as curl:
            result=collect(pages=1,aliases={},channels={'kofia_17':shared.CHANNELS['kofia_17']})
            urllib.assert_not_called();self.assertEqual(curl.call_count,1)
            self.assertFalse(result['holds'])
            self.assertEqual(result['unmatched_notices'][0]['source_id'],'kofia_17:987')
            command=curl.call_args.args[0]
            self.assertEqual(command[:2],['curl','--disable'])
            self.assertIn('--http1.1',command);self.assertIn('Accept-Encoding: identity',command)
            for flag in ('--compressed','--insecure','--location','-k','-L'):self.assertNotIn(flag,command)

    def test_kofia17_partial_curl_never_imports_and_is_bounded(self):
        partial=b'<html><table><tr><td><a href="view.do?seq=999">partial</a></td></tr>'
        with patch.object(shared,'_fetch_bytes_urllib') as urllib, patch.object(shared.subprocess,'run',return_value=SimpleNamespace(stdout=partial)) as curl, patch.object(shared.time,'sleep'):
            result=collect(pages=1,aliases={},channels={'kofia_17':shared.CHANNELS['kofia_17']})
            urllib.assert_not_called();self.assertEqual(curl.call_count,3)
            self.assertFalse(result['notices']);self.assertFalse(result['unmatched_notices'])
            self.assertEqual(len(result['holds']),1)

    def test_kofia17_curl_tls_http_and_size_failures_are_fatal(self):
        for code in (22,60,63):
            with patch.object(shared,'_fetch_bytes_urllib') as urllib, patch.object(shared.subprocess,'run',side_effect=subprocess.CalledProcessError(code,['curl'])) as curl, patch.object(shared.time,'sleep') as sleep:
                with self.assertRaises(subprocess.CalledProcessError):shared.fetch_bytes(shared.CHANNELS['kofia_17'],html_kind='listing')
                urllib.assert_not_called();self.assertEqual(curl.call_count,1);sleep.assert_not_called()

    def test_curl_preference_does_not_change_other_boards_or_detail_assets(self):
        for url,kind in ((KOFIA,'listing'),(shared.CHANNELS['kofia_17'],'detail'),(shared.CHANNELS['kofia_17'],None)):
            with patch.object(shared,'_fetch_bytes_urllib',return_value=b'<html>complete</html>') as urllib, patch.object(shared.subprocess,'run') as curl:
                self.assertEqual(shared.fetch_bytes(url,html_kind=kind),b'<html>complete</html>')
                urllib.assert_called_once();curl.assert_not_called()

    def test_multibyte_truncation_recovers_complete_listing_over_http11(self):
        complete = '<html><table><tr><td><a href="view.do?seq=777">한글 공고</a></td></tr></table></html>'.encode()
        partial = complete[:complete.index('글'.encode()) + 2]
        with patch.object(shared, '_fetch_bytes_urllib', return_value=partial), \
             patch.object(shared.subprocess, 'run', return_value=SimpleNamespace(stdout=complete)) as curl:
            result = collect(pages=1, aliases={}, channels={'kofia_212': KOFIA})
        self.assertFalse(result['holds'])
        self.assertEqual(result['unmatched_notices'][0]['title'], '한글 공고')
        self.assertIn('--http1.1', curl.call_args.args[0])
        self.assertNotIn('--http1.0', curl.call_args.args[0])

    def test_undecodable_200_uses_strict_whole_document_recovery(self):
        complete = b'<html>complete</html>'
        with patch.object(shared, '_fetch_bytes_urllib', return_value=b'<html>\xff\xff'), \
             patch.object(shared.subprocess, 'run', return_value=SimpleNamespace(stdout=complete)):
            self.assertEqual(shared.fetch_bytes(KOFIA, html_kind='listing'), complete)

    def test_permanently_undecodable_html_remains_bounded_failure(self):
        invalid = b'<html>\xff\xff</html>'
        with patch.object(shared, '_fetch_bytes_urllib', return_value=invalid) as fetch, \
             patch.object(shared.subprocess, 'run', return_value=SimpleNamespace(stdout=invalid)), \
             patch.object(shared.time, 'sleep'):
            with self.assertRaisesRegex(shared.IncompleteHTML, 'undecodable listing'):
                shared.fetch_bytes(KOFIA, html_kind='listing')
            self.assertEqual(fetch.call_count, 3)

    def test_transport_retries_temporary_timeout_and_server_error(self):
        errors = [TimeoutError('slow'), URLError(TimeoutError('slow')),
                  HTTPError(KOFIA, 503, 'busy', {}, None)]
        for error in errors:
            with self.subTest(error=type(error).__name__), \
                 patch.object(shared, '_fetch_bytes_urllib', side_effect=[error, b'complete']) as fetch, \
                 patch.object(shared.time, 'sleep') as sleep:
                self.assertEqual(shared.fetch_bytes(KOFIA), b'complete')
                self.assertEqual(fetch.call_count, 2)
                sleep.assert_called_once_with(1)

    def test_truncated_response_then_curl_timeout_retries_complete_read(self):
        with patch.object(shared, '_fetch_bytes_urllib', side_effect=IncompleteRead(b'partial', 10)), \
             patch.object(shared.subprocess, 'run', side_effect=[
                 subprocess.CalledProcessError(28, ['curl'], output=b'partial'),
                 SimpleNamespace(stdout=b'<html>complete</html>')]) as curl, \
             patch.object(shared.time, 'sleep'):
            self.assertEqual(shared.fetch_bytes(KOFIA), b'<html>complete</html>')
            self.assertEqual(curl.call_count, 2)
            command = curl.call_args.args[0]
            self.assertIn('--http1.1', command)
            self.assertNotIn('--http1.0', command)
            self.assertEqual(command[command.index('--user-agent') + 1],
                             'Mozilla/5.0 (LP public notice collector)')
            self.assertIn('Connection: close', command)
            self.assertNotIn('--insecure', command)
            self.assertNotIn('--location', command)

    def test_retries_stop_after_three_attempts_and_keep_failure_visible(self):
        with patch.object(shared, '_fetch_bytes_urllib', side_effect=TimeoutError('offline')) as fetch, \
             patch.object(shared.time, 'sleep') as sleep:
            with self.assertRaises(TimeoutError):
                shared.fetch_bytes(KOFIA)
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    def test_certificate_refusal_and_validation_errors_are_not_retried(self):
        errors = [URLError(ssl.SSLCertVerificationError('untrusted')),
                  HTTPError(KOFIA, 404, 'missing', {}, None),
                  ValueError('cross-host redirect'), ValueError('oversized response'),
                  subprocess.CalledProcessError(60, ['curl'])]
        for error in errors:
            with self.subTest(error=str(error)), \
                 patch.object(shared, '_fetch_bytes_urllib', side_effect=error) as fetch, \
                 patch.object(shared.time, 'sleep') as sleep:
                with self.assertRaises(type(error)):
                    shared.fetch_bytes(KOFIA)
                self.assertEqual(fetch.call_count, 1)
                sleep.assert_not_called()

    def test_collection_shares_four_extra_attempts_and_still_writes_holds(self):
        # Three failing boards get seven calls, not nine; each new run resets.
        for _ in range(2):
            with patch.object(shared, '_fetch_bytes_once', side_effect=TimeoutError('offline')) as fetch, \
                 patch.object(shared.time, 'sleep'):
                result = collect(pages=1, aliases={})
                self.assertEqual(fetch.call_count, 7)
                self.assertEqual(len(result['holds']), 3)
                self.assertFalse(result['notices'])
                self.assertTrue(all(h['stage'] == 'listing' for h in result['holds']))

    def test_http_200_truncation_uses_complete_http11_response(self):
        partial = b'<html><table><tr><td><a href="view.do?seq=777">partial row</a></td></tr>'
        complete = b'<html><table><tr><td><a href="view.do?seq=888">verified row</a></td></tr></table></html>'
        with patch.object(shared, '_fetch_bytes_urllib', return_value=partial) as urllib, \
             patch.object(shared.subprocess, 'run', return_value=SimpleNamespace(stdout=complete)) as curl:
            result = collect(pages=1, aliases={}, channels={'kofia_212': KOFIA})
        self.assertEqual(urllib.call_count, 1)
        self.assertEqual(curl.call_count, 1)
        self.assertFalse(result['holds'])
        self.assertEqual([r['source_id'] for r in result['unmatched_notices']], ['kofia_212:888'])
        self.assertEqual(result['coverage']['channel_pages']['kofia_212']['pages'][0]['count'], 1)

    def test_incomplete_http11_response_retries_with_existing_budget(self):
        partial = b'<html>incomplete'
        complete = b'<html><table><tr><td><a href="view.do?seq=919">new row</a></td></tr></table></html>'
        with patch.object(shared, '_fetch_bytes_urllib', side_effect=[partial, complete]) as urllib, \
             patch.object(shared.subprocess, 'run', return_value=SimpleNamespace(stdout=partial)) as curl, \
             patch.object(shared.time, 'sleep') as sleep:
            result = collect(pages=1, aliases={}, channels={'kofia_212': KOFIA})
        self.assertFalse(result['holds'])
        self.assertEqual(urllib.call_count, 2)
        self.assertEqual(curl.call_count, 1)
        sleep.assert_called_once_with(1)
        self.assertEqual(result['unmatched_notices'][0]['source_id'], 'kofia_212:919')

    def test_permanent_200_truncation_holds_without_importing_partial_rows(self):
        partial = b'<html><table><tr><td><a href="view.do?seq=777">partial</a></td></tr>'
        with patch.object(shared, '_fetch_bytes_urllib', return_value=partial) as urllib, \
             patch.object(shared.subprocess, 'run', return_value=SimpleNamespace(stdout=partial)) as curl, \
             patch.object(shared.time, 'sleep'):
            result = collect(pages=1, aliases={}, channels={'kofia_212': KOFIA, 'kofia_17': shared.CHANNELS['kofia_17'], 'kvca': KVCA})
        # Same run-wide four-extra-attempt budget as transport failures, with at
        # one curl for m17, with urllib plus curl recovery on other boards.
        self.assertEqual(urllib.call_count, 5)
        self.assertEqual(curl.call_count, 7)
        self.assertEqual(len(result['holds']), 3)
        self.assertTrue(all(h['error'] == 'incomplete listing HTML' for h in result['holds']))
        self.assertFalse(result['notices'])
        self.assertFalse(result['unmatched_notices'])
        self.assertEqual(result['update_policy'], 'upsert_successes_preserve_existing_on_holds')
        self.assertTrue(all(c['pages'][0]['status'] == 'error' for c in result['coverage']['channel_pages'].values()))

    def test_later_listing_keeps_one_retry_after_earlier_detail_exhausts_shared_pool(self):
        budget=shared._FetchRetryBudget(('early','later'))
        budget.channel='early'
        self.assertTrue(budget.consume('listing'))
        self.assertTrue(budget.consume('detail'))
        self.assertTrue(budget.consume('detail'))
        self.assertFalse(budget.consume('detail'))
        budget.finish('early');budget.channel='later'
        self.assertTrue(budget.consume('listing'))
        self.assertEqual(budget.remaining,0)
        self.assertFalse(budget.consume('listing'))

    def test_retry_allocation_and_failures_are_retained_without_response_or_error_text(self):
        with patch.object(shared,'_fetch_bytes_once',side_effect=TimeoutError('PRIVATE')),patch.object(shared.time,'sleep'):
            report=collect(pages=1,aliases={})
        transport=report['coverage']['transport']
        self.assertEqual(transport['extra_attempts_used'],4)
        self.assertEqual(transport['remaining'],0)
        events=transport['events']
        for channel in shared.CHANNELS:
            rows=[e for e in events if e['source_channel']==channel]
            self.assertGreaterEqual(len(rows),2)
            self.assertEqual(rows[0]['attempt'],1)
            self.assertTrue(rows[0]['retry'])
        self.assertEqual(sum(e['retry'] for e in events),4)
        self.assertNotIn('PRIVATE',str(transport))
        self.assertTrue(all(e['error_type']=='TimeoutError' for e in events))

    def test_unused_reservation_can_be_shared_after_its_channel_finishes(self):
        budget=shared._FetchRetryBudget(('healthy','later'))
        budget.finish('healthy');budget.channel='later'
        self.assertTrue(budget.consume('listing'))
        for _ in range(3):self.assertTrue(budget.consume('detail'))
        self.assertFalse(budget.consume('detail'))

    def test_kofia17_partial_transfer_uses_verified_framing_within_existing_budget(self):
        root=shared.CHANNELS['kofia_17'];budget=shared._FetchRetryBudget(('kofia_17',));budget.channel='kofia_17'
        complete=b'<html><table><tr><td><a href="view.do?seq=888">verified row</a></td></tr></table></html>'
        with patch.object(shared.subprocess,'run',side_effect=[subprocess.CalledProcessError(18,['curl']),SimpleNamespace(stdout=complete),SimpleNamespace(stdout=complete)]) as curl,patch.object(shared.time,'sleep'):
            self.assertEqual(shared.fetch_bytes(root,html_kind='listing',retry_budget=budget),complete)
            self.assertEqual(shared.fetch_bytes(root+'?page=2',html_kind='listing',retry_budget=budget),complete)
        commands=[c.args[0] for c in curl.call_args_list]
        self.assertIn('--http1.1',commands[0]);self.assertIn('--http1.0',commands[1]);self.assertIn('--http1.0',commands[2])
        self.assertEqual(budget.remaining,3)
        self.assertEqual([e['framing_recovery'] for e in budget.events],[False,True,True])
        self.assertTrue(all('--insecure' not in c and '--location' not in c for c in commands))

    def test_timeout_does_not_select_framing_recovery_and_partial_fallback_never_imports(self):
        root=shared.CHANNELS['kofia_17']
        with patch.object(shared.subprocess,'run',side_effect=[subprocess.CalledProcessError(28,['curl']),SimpleNamespace(stdout=b'<html>complete</html>')]) as curl,patch.object(shared.time,'sleep'):
            shared.fetch_bytes(root,html_kind='listing')
        self.assertTrue(all('--http1.1' in c.args[0] for c in curl.call_args_list))
        with patch.object(shared.subprocess,'run',side_effect=[subprocess.CalledProcessError(18,['curl']),SimpleNamespace(stdout=b'<html>partial'),SimpleNamespace(stdout=b'<html>partial')]) as curl,patch.object(shared.time,'sleep'):
            with self.assertRaises(shared.IncompleteHTML):shared.fetch_bytes(root,html_kind='listing')
        self.assertEqual(curl.call_count,3)

    def test_complete_empty_board_is_valid_and_does_not_follow_pagination(self):
        empty = '<html><table><thead><tr><th>번호</th><th>제목</th><th>작성일</th></tr></thead><tbody><tr><td colspan="5">등록된 게시물이 없습니다.</td></tr></tbody></table><a href="?page=2">2</a></html>'
        calls = []
        def fetch(url, referer=None):
            calls.append(url)
            return empty.encode()
        result = collect(fetch=fetch, pages=3, aliases={}, channels={'kofia_212': KOFIA})
        self.assertEqual(calls, [KOFIA])
        self.assertFalse(result['holds'])
        self.assertEqual(result['coverage']['channel_pages']['kofia_212']['pages'][0], {'page': 1, 'url': KOFIA, 'status': 'ok', 'count': 0})

    def test_complete_error_page_or_unlabelled_empty_message_is_not_success(self):
        for html in ('<html>Access denied</html>', '<html>등록된 게시물이 없습니다.</html>',
                     '<html><table><tr><td colspan="5">등록된 게시물이 없습니다.</td></tr></table></html>'):
            with self.subTest(html=html):
                result = collect(fetch=lambda url: html.encode(), pages=1, aliases={}, channels={'kofia_212': KOFIA})
                self.assertEqual(len(result['holds']), 1)
                self.assertEqual(result['holds'][0]['error'], 'listing parser found no notice rows')

    def test_novel_listing_ids_dates_and_pagination(self):
        html='''<html><table><tr><td>1</td><td><a href="listbody.html?po_no=99981">미래에셋증권</a></td><td><a href="listbody.html?po_no=99981">2026년 고용보험기금 PE 선정</a></td><td>2026-08-07</td><td>2026-08-20</td></tr></table><a href="list.html?a_cd=8&amp;page=2">2</a></html>'''
        rows,pages=parse_listing(html,KVCA,'kvca')
        self.assertEqual(rows[0]['source_id'],'kvca:99981')
        self.assertEqual(rows[0]['date'],'2026-08-07')
        self.assertEqual(rows[0]['issuer_name'],'미래에셋증권')
        self.assertEqual(pages[2],'https://www.kvca.or.kr/Program/invest/list.html?a_cd=8&page=2')

    def test_kofia_unknown_date_not_title_year_or_deadline(self):
        html='<table><tr><td>7</td><td><span><a href="./view.do?seq=98989"></span>[신협중앙회] 2026년 국내 PE 블라인드 공고</a></td><td>날짜 미기재</td></tr></table>'
        rows,_=parse_listing(html,KOFIA,'kofia_212')
        self.assertIsNone(rows[0]['date'])
        self.assertIsNone(valid_date('2026-02-30'))
        self.assertEqual(rows[0]['source_id'],'kofia_212:98989')

    def test_ocio_relationship_and_author_priority(self):
        aliases={'kgrowth':['한국성장금융'],'ibk':['IBK기업은행'],'moel_eif':['고용보험기금'],'moel_iaci':['산재보험기금']}
        self.assertEqual(match_issuer('고용보험기금 선정','미래에셋증권','',aliases),('moel_eif','fund_explicit'))
        self.assertEqual(match_issuer('산재보험기금 선정','삼성자산운용','',aliases),('moel_iaci','fund_explicit'))
        self.assertEqual(match_issuer('IBK기업은행 혁신펀드','한국성장금융','',aliases),('kgrowth','issuer_field'))
        self.assertEqual(match_issuer('운용사 모집','미래에셋증권','',aliases),(None,'unmatched'))

    def test_source_scope_requires_explicit_blind_and_pe(self):
        self.assertEqual(classify_scope('국내 사모펀드 공고',''),'needs_confirmation')
        self.assertEqual(classify_scope('국내 PEF 공고',''),'needs_confirmation')
        self.assertEqual(classify_scope('국내 PE·VC 블라인드 선정',''),'mixed_pe_blind')
        self.assertEqual(classify_scope('국내 VC 선정',''),'vc_only')
        self.assertEqual(classify_scope('해외 PE 블라인드 선정',''),'outside')
        self.assertEqual(classify_scope('국내 PE 블라인드 선정',''),'pe_blind')

    def test_manager_office_is_not_domestic_investment(self):
        title='PEF 블라인드 펀드 위탁운용사 선정'
        office='선정대상\n • 사무소의 소재지가 국내인 운용사'
        self.assertEqual(classify_scope(title, office),'needs_confirmation')
        mandate='\n'+'별도 조건\n'*40+'• 펀드 규모의 67% 이상을 국내 소재 기업에 투자'
        self.assertEqual(classify_scope(title, office+mandate),'pe_blind')
        self.assertEqual(classify_scope('PE·VC 블라인드 선정', office+mandate),'mixed_pe_blind')
        self.assertEqual(classify_scope('해외 PE 블라인드 선정', office+mandate),'outside')
        self.assertEqual(classify_scope(title, office+mandate+'하지 않음'),'needs_confirmation')
        self.assertEqual(classify_scope(title, office+'\n'+'별도 조건\n'*40+'국내 소재 기업 정의'),'needs_confirmation')

    def test_prior_fund_blind_requirement_is_not_offered_scope(self):
        self.assertEqual(classify_scope('국내 PEF 모집', '기존 블라인드펀드 소진율 60% 이상인 운용사'), 'needs_confirmation')
        self.assertEqual(classify_scope('국내 PEF 모집', '최근 블라인드펀드 GP 모집 이력 보유자만 지원 가능'), 'needs_confirmation')

    def test_global_brand_requires_current_offering_evidence(self):
        title = '정책금융기관 글로벌 스케일업 협력펀드 위탁운용사 선정계획 공고'
        for body in ['', '선정계획은 첨부파일을 참조하십시오.',
                     '기존 국내 블라인드 PEF 운용경험과 소진율을 평가합니다.']:
            self.assertEqual(classify_scope(title, body), 'needs_confirmation')
        self.assertEqual(classify_scope(title, '선정유형: 국내 블라인드 PEF 모집'), 'pe_blind')
        self.assertEqual(classify_scope(title, '선정유형: 블라인드 PEF 모집'), 'needs_confirmation')
        self.assertEqual(classify_scope('해외 글로벌 PE 블라인드 선정', ''), 'outside')

    def test_reversed_kvca_dates_use_labelled_registration_not_fake_original_date(self):
        html='<table><tr><th>공고명</th><td>국내 PE 블라인드</td></tr><tr><th>공고일</th><td>2026-08-31</td><th>신청기한</th><td>2026-08-14</td></tr><tr><th>등록일</th><td>2026-08-05</td></tr><tr><th>공고 내용</th><td>국내 PE 블라인드 모집</td></tr></table>'
        d=parse_detail(html,KVCA,'kvca')
        self.assertEqual(d['date'],'2026-08-05')
        self.assertEqual(d['claimed_official_date'],'2026-08-31')
        self.assertTrue(d['date_conflict'])
        self.assertEqual(d['date_basis'],'association_registered_at')

    def test_foreign_notice_link_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_listing('<table><tr><td><a href="https://evil.example/view.do?seq=4">공고</a></td></tr></table>',KOFIA,'kofia_212')

    def test_detail_excludes_navigation_and_retains_links(self):
        html='''<nav>국내 PE VC 블라인드</nav><table><tr><th>제목</th><td>[신협중앙회] 공고</td></tr><tr><th>작성일</th><td>2026-10-01 13:00</td></tr><tr><th>첨부1</th><td><a href="./down.do?seq=98989&amp;file_seq=1">공고문.hwpx</a></td></tr><tr><th>내용</th></tr><tr><td><div id="write">실제 <span>P</span><span>E</span> 내용 <a href="https://cu.co.kr/original">원공고</a></div></td></tr></table>'''
        detail=parse_detail(html,KOFIA,'kofia_212')
        self.assertNotIn('블라인드',detail['body'])
        self.assertIn('PE 내용',detail['body'])
        self.assertEqual(detail['date'],'2026-10-01')
        self.assertEqual(detail['attachments'][0]['url'],'https://www.kofia.or.kr/brd/m_212/down.do?seq=98989&file_seq=1')
        self.assertEqual(detail['original_links'][0]['url'],'https://cu.co.kr/original')

    def test_attachment_failure_preserves_notice_and_complete_text_is_not_cut(self):
        listing='<html><table><tr><td>1</td><td><a href="view.do?seq=909">[신협중앙회] 국내 PE 블라인드</a></td><td>2026-10-01</td></tr></table></html>'
        detail='<html><table><tr><th>제목</th><td>[신협중앙회] 국내 PE 블라인드</td></tr><tr><th>첨부1</th><td><a href="down.do?seq=909">공고문.pdf</a></td></tr><tr><td><div id="write">국내 PE 블라인드 모집</div></td></tr></table></html>'
        def fetch(url,referer=None):
            if url==KOFIA:return listing.encode()
            if 'view.do' in url:return detail.encode()
            return b'%PDF attachment'
        options=dict(fetch=fetch,aliases={'cu':['신협중앙회']},channels={'kofia_212':KOFIA})
        text='공고 원문 '+('x'*100001)+' 마지막 조건'
        with patch('services.lp.src.lp_attachment_text.extract_attachment',return_value={'text':text}):
            result=collect(**options)
        self.assertEqual(next(iter(result['notices'][0]['attachment_texts'].values())),text)
        with patch('services.lp.src.lp_attachment_text.extract_attachment',side_effect=ValueError('unsupported')):
            result=collect(**options)
        self.assertEqual(len(result['notices']),1)
        self.assertEqual(result['holds'][0]['stage'],'attachment')

    def test_failure_holds_do_not_discard_successful_notices(self):
        listing='''<html><table><tr><td>1</td><td><a href="view.do?seq=909">[신협중앙회] 국내 PE 블라인드</a></td><td>2026-10-01</td></tr><tr><td>2</td><td><a href="view.do?seq=910">[신협중앙회] 국내 PE 블라인드 추가공고</a></td><td>2026-10-02</td></tr></table></html>'''
        detail='''<html><table><tr><th>제목</th><td>[신협중앙회] 국내 PE 블라인드</td></tr><tr><th>작성일</th><td>2026-10-01</td></tr><tr><td><div id="write">국내 PE 블라인드 공개모집</div></td></tr></table></html>'''
        def fetch(url,referer=None):
            if url==KOFIA:return listing.encode()
            if 'seq=909' in url:return detail.encode()
            raise TimeoutError('unavailable')
        result=collect(fetch=fetch,aliases={'cu':['신협중앙회']},channels={'kofia_212':KOFIA,'kofia_17':'https://www.kofia.or.kr/brd/m_17/list.do'})
        self.assertEqual(len(result['notices']),1)
        self.assertEqual(result['notices'][0]['source_id'],'kofia_212:909')
        self.assertEqual({h['stage'] for h in result['holds']},{'listing','detail'})
        self.assertEqual(result['update_policy'],'upsert_successes_preserve_existing_on_holds')

    def test_view_counter_changes_do_not_change_source_fingerprint_and_missing_date_is_held(self):
        listing='<html><table><tr><td>1</td><td><a href="view.do?seq=909">[신협중앙회] 국내 PE 블라인드</a></td><td>2026-10-01</td></tr></table></html>'
        def response(counter,has_date=True):
            stamp='<tr><th>작성일</th><td>2026-10-01</td></tr>' if has_date else ''
            return '<html><table><tr><th>제목</th><td>[신협중앙회] 국내 PE 블라인드</td></tr>'+stamp+'<tr><th>조회수</th><td>'+str(counter)+'</td></tr><tr><td><div id="write">국내 PE 블라인드 공개모집</div></td></tr></table></html>'
        def run(counter,has_date=True):
            def fetch(url,referer=None):
                if url==KOFIA:return listing.replace('2026-10-01','날짜 없음').encode() if not has_date else listing.encode()
                return response(counter,has_date).encode()
            return collect(fetch=fetch,aliases={'cu':['신협중앙회']},channels={'kofia_212':KOFIA})
        self.assertEqual(run(1)['notices'][0]['sha256'],run(99)['notices'][0]['sha256'])
        missing=run(1,False)
        self.assertFalse(missing['notices'])
        self.assertEqual(missing['holds'][0]['stage'],'detail')

if __name__=='__main__':unittest.main()


class ReviewedHistoryTests(unittest.TestCase):
    URL = 'https://www.kvca.or.kr/Program/invest/listbody.html?a_gb=board&a_cd=8&a_item=0&sm=2_2_2&keyfield=&key=&page=11&po_no=680'
    ALIASES = {'kbiz': ['중소기업중앙회']}

    def review(self, **changes):
        review = dict(institution_id='kbiz', source_channel='kvca', source_id='kvca:680', url=self.URL,
                      title='2025년도 중소기업중앙회 국내 블라인드 PE펀드 선정 공고', date='2025-09-15',
                      issuer_name='중소기업중앙회', sha256='a' * 64, attachment_sha256={'f': 'b' * 64},
                      reviewed_at='2026-12-03')
        return {**review, **changes}

    def notice(self, review, **changes):
        notice = dict(source_id=review['source_id'], title=review['title'], date=review['date'],
                      sha256='a' * 64, attachment_hashes={'f': 'b' * 64}, source_provenance={})
        return {**notice, **changes}

    def run_reviewed(self, review, notice):
        notices, holds = [], []
        with patch.object(shared, 'collect_notice', return_value=notice):
            stats = shared.collect_reviewed([review], set(), notices, holds, None, None, self.ALIASES, '2026-12-03')
        return stats, notices, holds

    def test_matching_fingerprints_enter_the_archive_input(self):
        review = self.review()
        stats, notices, holds = self.run_reviewed(review, self.notice(review))
        self.assertEqual((stats['collected'], holds), (1, []))
        self.assertEqual(notices[0]['source_provenance']['reviewed_history'], {'reviewed_at': '2026-12-03'})

    def test_changed_body_or_document_is_held_not_collected(self):
        review = self.review()
        for change in ({'sha256': 'c' * 64}, {'attachment_hashes': {}}, {'date': '2025-09-18'}):
            stats, notices, holds = self.run_reviewed(review, self.notice(review, **change))
            self.assertEqual((stats['held'], notices), (1, []))
            self.assertEqual(holds[-1]['stage'], 'reviewed_history')

    def test_foreign_host_or_issuer_is_held_before_any_read(self):
        for review in (self.review(url=self.URL.replace('www.kvca.or.kr', 'example.com')),
                       self.review(title='2025년도 새마을금고 블라인드 PE', issuer_name='')):
            with patch.object(shared, 'collect_notice', side_effect=AssertionError('read')) as read:
                notices, holds = [], []
                shared.collect_reviewed([review], set(), notices, holds, None, None, self.ALIASES, '2026-12-03')
            read.assert_not_called()
            self.assertEqual(len(holds), 1)

    def test_reviewed_list_file_is_well_formed(self):
        reviews = shared.load_reviewed()
        self.assertTrue(reviews)
        for review in reviews:
            self.assertEqual(shared.source_id(review['url'], review['source_channel']), review['source_id'])
            self.assertRegex(review['sha256'], '^[0-9a-f]{64}$')
            self.assertTrue(review['attachment_sha256'])
