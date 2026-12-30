"""B-8a: SEMA overseas block selects one Seoul request only on observed block shapes."""
import hashlib
import io
import unittest
from unittest.mock import Mock, patch
import http.client
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from services.lp.src import lp_regional_transport as relay
from services.lp.src import collect_lp_institution_boards as boards

ROOT = 'https://www.sema.or.kr/sema/bbs/B0000022/list.do?menuNo=200017&optn1=S&searchCnd=1'
LIST = ROOT + '&searchWrd=' + quote('블라인드') + '&pageIndex=1'
DETAIL = ('https://www.sema.or.kr/sema/bbs/B0000022/view.do?nttId=36040&menuNo=200017'
          '&searchWrd=%ED%8E%80%EB%93%9C&searchCnd=1&optn1=S&pageIndex=2')
FILE = ('https://www.sema.or.kr/sema/cmmn/file/fileDown.do?menuNo=200017'
        '&atchFileId=00000000000000000000000000006689&fileSn=1')
BLOCK = 'https://maintenance.kisti.re.kr/sema_work_261201.html'


class SemaRouteTests(unittest.TestCase):
    def test_official_routes(self):
        for url in [LIST, ROOT + '&searchWrd=&pageIndex=3', DETAIL, FILE,
                    'https://www.sema.or.kr/sema/bbs/B0000022/view.do?nttId=1&menuNo=200017']:
            self.assertEqual(relay.sema_url(url), url)
        self.assertEqual(relay.sema_url(ROOT, referer=True), ROOT)

    def test_rejected_routes(self):
        bad = [ROOT, LIST.replace('B0000022', 'B0000024'), LIST + '&x=1', LIST.replace('pageIndex=1', 'pageIndex=0'),
               LIST.replace('pageIndex=1', 'pageIndex=1000'), ROOT + '&searchWrd=' + quote('임의') + '&pageIndex=1',
               LIST.replace('https:', 'http:'), LIST.replace('www.sema.or.kr', 'www.sema.or.kr:444'), LIST + '#f',
               LIST.replace('/sema/bbs/', '/sema/../bbs/'), LIST.replace('/sema/bbs/', '/sema/%62bs/'),
               FILE + '&fileSn=2', FILE.replace('menuNo=200017&', ''), 'https://www.sema.or.kr/', BLOCK]
        for url in bad:
            with self.assertRaises(ValueError, msg=url):
                relay.sema_url(url)
        with self.assertRaises(ValueError):
            relay.sema_url(FILE, referer=True)


def regional_response(raw):
    response = Mock()
    response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
    response.read.return_value = raw
    response.headers = {'X-LP-Source-Region': 'icn1', 'X-LP-Upstream-SHA256': hashlib.sha256(raw).hexdigest()}
    return response


class SemaSessionTests(unittest.TestCase):
    # The SEMA relay is off (lp_regional_transport.RELAY_OFF); its dormant path stays tested.
    def setUp(self):
        switch = patch.object(relay, 'RELAY_OFF', frozenset())
        switch.start()
        self.addCleanup(switch.stop)
        self.config = boards.load_configs()['sema']
        self.session = boards.Session(self.config)

    def direct(self, effect):
        self.session.opener = Mock()
        self.session.opener.open.side_effect = effect

    def test_maintenance_redirect_uses_one_regional_request(self):
        handler = boards.SemaRedirect({'www.sema.or.kr'})
        with self.assertRaises(boards.SemaRunnerBlocked):
            handler.redirect_request(Mock(full_url=LIST), None, 302, 'Found', {}, BLOCK)
        self.direct(boards.SemaRunnerBlocked(BLOCK))
        with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': 'test-token'}), \
                patch.object(relay, 'build_opener') as opener:
            opener.return_value.open.return_value = regional_response(b'<html>official</html>')
            self.assertEqual(self.session(LIST, ROOT), b'<html>official</html>')
            self.assertEqual(opener.return_value.open.call_count, 1)
        self.assertEqual(self.session.regional_fetches, 1)

    def test_410_and_block_page_select_regional_but_other_errors_do_not(self):
        page = '<html>해외 접속 제한 안내</html>'.encode()
        for effect in [HTTPError(LIST, 410, 'Gone', {}, io.BytesIO(b'')), [regional_response(page)]]:
            self.direct(effect)
            with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': 'test-token'}), \
                    patch.object(boards, 'fetch_sema', return_value=b'ok') as fetch:
                self.assertEqual(self.session(DETAIL, LIST), b'ok')
                fetch.assert_called_once_with(DETAIL, LIST, 'test-token')
        self.direct(HTTPError(LIST, 404, 'Not Found', {}, io.BytesIO(b'')))
        with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': 'test-token'}), \
                patch.object(boards, 'fetch_sema') as fetch:
            with self.assertRaises(HTTPError):
                self.session(LIST, ROOT)
            fetch.assert_not_called()
        other = boards.SemaRedirect({'www.sema.or.kr'})
        with self.assertRaises(ValueError):
            other.redirect_request(Mock(full_url=LIST), None, 302, 'Found', {}, 'https://maintenance.kisti.re.kr/other.html')

    def test_block_without_token_fails_and_other_institutions_keep_plain_redirect(self):
        self.direct(boards.SemaRunnerBlocked(BLOCK))
        with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': ''}):
            with self.assertRaisesRegex(ValueError, 'regional transport unavailable'):
                self.session(LIST, ROOT)
        self.assertFalse(boards.sema_block_page(b'<table class="dataTbl">' + '해외 접속 제한'.encode() + b'</table>'))
        kfcc = boards.Session(boards.load_configs()['kfcc'])
        self.assertFalse(any(isinstance(h, boards.SemaRedirect) for h in kfcc.opener.handlers))

    def test_dropped_connection_twice_selects_seoul_for_rest_of_run(self):
        dropped = http.client.RemoteDisconnected('Remote end closed connection without response')
        self.direct([dropped, URLError(TimeoutError('timed out'))])
        with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': 'test-token'}), \
                patch.object(boards.time, 'sleep'), \
                patch.object(boards, 'fetch_sema', return_value=b'ok') as fetch:
            self.assertEqual(self.session(LIST, ROOT), b'ok')
            self.assertEqual(self.session.opener.open.call_count, 2)
            self.assertEqual(self.session(DETAIL, LIST), b'ok')
            self.assertEqual(self.session.opener.open.call_count, 2)
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(self.session.regional_fetches, 2)

    def test_one_drop_then_success_and_non_connection_errors_stay_direct(self):
        dropped = ConnectionResetError('reset')
        self.direct([dropped, regional_response(b'<html>direct</html>')])
        with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': 'test-token'}), \
                patch.object(boards.time, 'sleep'), patch.object(boards, 'fetch_sema') as fetch:
            self.assertEqual(self.session(LIST, ROOT), b'<html>direct</html>')
            fetch.assert_not_called()
        self.assertFalse(self.session.sema_runner_dropped)
        for error in [URLError(ssl.SSLCertVerificationError('bad cert')),
                      URLError(socket.gaierror(socket.EAI_NONAME, 'no name')),
                      HTTPError(LIST, 503, 'Unavailable', {}, io.BytesIO(b''))]:
            self.assertFalse(boards.sema_connection_dropped(error), error)
        session = boards.Session(self.config)
        session.opener = Mock(); session.opener.open.side_effect = [ConnectionResetError(), ConnectionResetError()]
        with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': ''}), patch.object(boards.time, 'sleep'):
            with self.assertRaises(ConnectionResetError):
                session(LIST, ROOT)
        kfcc = boards.Session(boards.load_configs()['kfcc'])
        kfcc.opener = Mock(); kfcc.opener.open.side_effect = [ConnectionResetError(), ConnectionResetError()]
        url = kfcc.config['listing_url']
        with patch.dict('os.environ', {'LP_SOURCE_WORKER_TOKEN': 'test-token'}), patch.object(boards.time, 'sleep'), \
                patch.object(boards, 'fetch_sema') as fetch:
            with self.assertRaises(ConnectionResetError):
                kfcc(url)
            fetch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
