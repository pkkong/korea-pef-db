"""Tests never reach a real host.

Installed for every test run: by scripts/run_regression_tests.py for each test file, and by this
package's __init__ for `python -m unittest services.lp.tests...` (the GitHub workflow steps). A test
that would open a connection to anything but this machine, or start curl/wget for a remote URL, fails
at once instead of sending the request. 12/31 a test sent real requests to 금투협 through a code path
whose fake no longer matched; this guard makes that impossible.
"""
from __future__ import annotations

import os
import socket
import subprocess
from urllib.parse import urlsplit

LOCAL = frozenset({'localhost', '127.0.0.1', '::1', ''})
_installed = False


class NetworkBlocked(OSError):
    """A test tried to reach a real host."""


def _local(host) -> bool:
    return str(host or '').strip('[]').lower() in LOCAL


def _remote_urls(args):
    for arg in args:
        text = str(arg)
        if '://' in text:
            host = urlsplit(text).hostname
            if not _local(host):
                yield text


def _check_command(args):
    if isinstance(args, (list, tuple)) and args and os.path.basename(str(args[0])) in ('curl', 'wget'):
        remote = list(_remote_urls(args))
        if remote:
            raise NetworkBlocked(f'test network guard: {os.path.basename(str(args[0]))} {urlsplit(remote[0]).hostname}')


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    real_connection = socket.create_connection

    def create_connection(address, *args, **kwargs):
        if not _local(address[0] if isinstance(address, tuple) else address):
            raise NetworkBlocked(f'test network guard: {address[0] if isinstance(address, tuple) else address}')
        return real_connection(address, *args, **kwargs)

    real_connect = socket.socket.connect

    def connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _local(address[0]):
            raise NetworkBlocked(f'test network guard: {address[0]}')
        return real_connect(self, address)

    real_popen_init = subprocess.Popen.__init__

    def popen_init(self, args, *rest, **kwargs):
        _check_command(args)
        return real_popen_init(self, args, *rest, **kwargs)

    socket.create_connection = create_connection
    socket.socket.connect = connect
    subprocess.Popen.__init__ = popen_init
