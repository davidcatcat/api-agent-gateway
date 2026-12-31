"""Exercise connect, TLS handshake and request-send deadlines."""
import errno
import io
import socket
import socketserver
import threading
import types
import unittest
from contextlib import contextmanager
from unittest import mock

from api_agent_gateway.adapters import ModelError, _JsonTransport, make_adapter


@contextmanager
def stalled_reader_server():
    """Accept a TCP connection and stop reading until the event is set."""
    stop = threading.Event()
    started = threading.Event()

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            started.set()
            stop.wait(30)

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
    if not started.is_set():
        raise AssertionError('expected the client to connect to the stand-in server')


class _FakeClock:
    def __init__(self, start=100.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, delta):
        self.now += delta


class RequestDeadlineTests(unittest.TestCase):
    def test_stalled_request_send_hits_timeout(self):
        payload = b'x' * (8 * 1024 * 1024)
        with stalled_reader_server() as url:
            with self.assertRaises(ModelError) as caught:
                _JsonTransport(url, {}).post(payload, 0.2)
        self.assertEqual(caught.exception.code, 'TIMEOUT')

    def test_connect_and_tls_share_remaining_deadline(self):
        clock = _FakeClock(100.0)
        addrs = [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', 443)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.2', 443)),
        ]

        sock1 = mock.MagicMock()
        sock1.connect.side_effect = lambda _sa: (clock.advance(3.0), (_ for _ in ()).throw(
            OSError(errno.ECONNREFUSED, 'refused')))

        sock2 = mock.MagicMock()
        sock2.connect.side_effect = lambda _sa: clock.advance(2.0)

        tls_sock = mock.MagicMock()
        tls_timeouts = []

        def tls_settimeout(val):
            tls_timeouts.append(val)

        tls_sock.settimeout.side_effect = tls_settimeout
        tls_sock.send.side_effect = lambda buf: (clock.advance(1.0), len(buf))[1]
        tls_sock.makefile.return_value = io.BufferedReader(
            io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}'))

        wrap_timeouts = []
        fake_ctx = mock.MagicMock()

        def wrap_socket(sock, **_kwargs):
            wrap_timeouts.append(sock.settimeout.call_args.args[0])
            clock.advance(1.0)
            return tls_sock

        fake_ctx.wrap_socket.side_effect = wrap_socket

        with (mock.patch('time.monotonic', side_effect=clock),
              mock.patch('socket.getaddrinfo', return_value=addrs),
              mock.patch('socket.socket', side_effect=[sock1, sock2]),
              mock.patch('ssl.create_default_context', return_value=fake_ctx)):
            obj = _JsonTransport('https://gateway.example/v1/chat/completions', {}).post(b'{}', 10.0)

        self.assertEqual(obj, {})
        self.assertEqual(sock1.settimeout.call_args_list, [mock.call(10.0)])
        sock1.close.assert_called_once()
        self.assertEqual(sock2.settimeout.call_args_list, [mock.call(7.0), mock.call(5.0)])
        self.assertEqual(wrap_timeouts, [5.0])
        self.assertEqual(tls_timeouts[:2], [4.0, 3.0])
        self.assertTrue(len(tls_timeouts) >= 3 and all(t == 2.0 for t in tls_timeouts[2:]))
        tls_sock.close.assert_called_once()

    def test_exhausted_deadline_between_addresses_stops_and_closes(self):
        clock = _FakeClock(100.0)
        addrs = [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', 443)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.2', 443)),
        ]
        sock1 = mock.MagicMock()
        sock1.connect.side_effect = lambda _sa: (clock.advance(5.0), (_ for _ in ()).throw(
            OSError(errno.ECONNREFUSED, 'refused')))
        sock2 = mock.MagicMock()

        with (mock.patch('time.monotonic', side_effect=clock),
              mock.patch('socket.getaddrinfo', return_value=addrs),
              mock.patch('socket.socket', side_effect=[sock1, sock2])):
            with self.assertRaises(ModelError) as caught:
                _JsonTransport('https://gateway.example/v1/chat/completions', {}).post(b'{}', 5.0)

        self.assertEqual(caught.exception.code, 'TIMEOUT')
        sock1.close.assert_called_once()
        sock2.connect.assert_not_called()

    def test_exhausted_deadline_before_tls_stops_and_closes(self):
        clock = _FakeClock(100.0)
        addrs = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', 443))]
        sock1 = mock.MagicMock()
        sock1.connect.side_effect = lambda _sa: clock.advance(5.0)
        fake_ctx = mock.MagicMock()

        with (mock.patch('time.monotonic', side_effect=clock),
              mock.patch('socket.getaddrinfo', return_value=addrs),
              mock.patch('socket.socket', return_value=sock1),
              mock.patch('ssl.create_default_context', return_value=fake_ctx)):
            with self.assertRaises(ModelError) as caught:
                _JsonTransport('https://gateway.example/v1/chat/completions', {}).post(b'{}', 5.0)

        self.assertEqual(caught.exception.code, 'TIMEOUT')
        fake_ctx.wrap_socket.assert_not_called()
        sock1.close.assert_called_once()

    def test_all_three_adapters_map_request_send_timeout(self):
        payload = b'x' * (8 * 1024 * 1024)
        for name in ('openai-chat-tools', 'anthropic-messages', 'gemini-generate-content'):
            with self.subTest(adapter=name), stalled_reader_server() as url:
                profile = types.SimpleNamespace(
                    adapter=name, base_url=url, model='fake-model', auth_env=None,
                    context_cap_tokens=200000, max_output_tokens=4096,
                    allowed_data_classes=['synthetic'], session_expiry_hours=72,
                    timeout_seconds=0.2, tool_choice='auto', request_extra={},
                )
                adapter = make_adapter(profile, None)
                with self.assertRaises(ModelError) as caught:
                    adapter.call(payload, 0.2)
                self.assertEqual(caught.exception.code, 'TIMEOUT')


if __name__ == '__main__':
    unittest.main()
