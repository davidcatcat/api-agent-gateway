"""Exercise HTTP framing against a single loopback connection."""
import socketserver
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler

from helpers import GatewayCase
from api_agent_gateway.adapters import ModelError, _JsonTransport


OK = b'HTTP/1.1 200 OK\r\n'
CHUNKED = OK + b'Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n'


@contextmanager
def response(prefix, piece=b''):
    stop = threading.Event()
    started = threading.Event()
    exhausted = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            try:
                self.wfile.write(prefix)
                started.set()
                if piece:
                    # A broken client eventually sees EOF. A working client
                    # ends the wait while the server still has data to send.
                    for _ in range(60):
                        self.wfile.write(piece)
                        if stop.wait(0.05):
                            return
                    exhausted.set()
            except (BrokenPipeError, ConnectionResetError):
                pass

    Handler.timeout = 5
    with socketserver.TCPServer(('127.0.0.1', 0), Handler) as server:
        server.timeout = 5
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_address[1]}/v1'
        finally:
            stop.set()
            thread.join()
    if not started.is_set() or exhausted.is_set():
        raise AssertionError('expected the call to finish during the scripted response')


class ResponseDeadlineTests(unittest.TestCase):
    def assert_timeout(self, prefix, piece):
        with response(prefix, piece) as url:
            with self.assertRaises(ModelError) as caught:
                _JsonTransport(url, {}).post(b'{}', 0.5)
        self.assertEqual(caught.exception.code, 'TIMEOUT')

    def test_partial_status(self):
        self.assert_timeout(OK[:-2], b'.')

    def test_partial_header(self):
        self.assert_timeout(OK + b'X-Note: ', b'a')

    def test_interim_replies(self):
        self.assert_timeout(b'', b'HTTP/1.1 100 Continue\r\n\r\n')

    def test_partial_chunk_size(self):
        self.assert_timeout(CHUNKED, b'0')

    def test_complete_answers(self):
        for wire in (OK + b'Content-Length: 2\r\n\r\n{}',
                     CHUNKED + b'1\r\n{\r\n1\r\n}\r\n0\r\n\r\n'):
            with self.subTest(wire=wire), response(wire) as url:
                self.assertEqual(_JsonTransport(url, {}).post(b'{}', 5), {})


class RunDeadlineTests(GatewayCase):
    def test_header_timeout_writes_result_and_releases_session(self):
        with response(OK + b'X-Note: ', b'a') as url:
            self.write_profiles(base_url=url, auth_env=None, timeout_seconds=1)
            code, result, audit = self.run_task(env_extra={'GW_TEST_KEY': ''})
        self.assertEqual((code, result['status'], result['code']), (4, 'MODEL_ERROR', 'TIMEOUT'))
        self.assert_audit_ok(audit, result)
        code, ended = self.end(result['session_id'])
        self.assertEqual((code, ended['status']), (0, 'ENDED'))


if __name__ == '__main__':
    unittest.main()
