"""The test network guard is on in every run and blocks real hosts only."""
import socket
import subprocess
import unittest

from services.lp.tests.network_guard import NetworkBlocked


class NetworkGuard(unittest.TestCase):
    def test_remote_connections_and_tools_are_blocked(self):
        with self.assertRaises(NetworkBlocked):
            socket.create_connection(('www.kofia.or.kr', 443), timeout=1)
        with self.assertRaises(NetworkBlocked):
            socket.socket().connect(('192.0.2.1', 443))
        for tool in ('curl', 'wget'):
            with self.assertRaises(NetworkBlocked):
                subprocess.run([tool, 'https://www.kofia.or.kr/brd/m_212/list.do'], capture_output=True)
        with self.assertRaises(NetworkBlocked):
            subprocess.run(['/usr/bin/curl', '--disable', 'https://example.org/'], capture_output=True)

    def test_this_machine_and_plain_commands_still_work(self):
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        try:
            socket.create_connection(server.getsockname(), timeout=1).close()
        finally:
            server.close()
        self.assertEqual(subprocess.run(['echo', 'ok'], capture_output=True, text=True).stdout.strip(), 'ok')


if __name__ == '__main__':
    unittest.main()
