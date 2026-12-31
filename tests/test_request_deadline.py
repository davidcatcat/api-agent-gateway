"""Exercise request-side deadlines across connect, TLS handshake, and send."""
import errno
import io
import os
import socket
import ssl
import sys
import threading
import types
import unittest
from contextlib import contextmanager
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from api_agent_gateway.adapters import ModelError, _JsonTransport, make_adapter  # noqa: E402


@contextmanager
def stalled_server():
    accepted = threading.Event()
    stop = threading.Event()
    exhausted = threading.Event()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve():
        conn, _ = listener.accept()
        accepted.set()
        try:
            if not stop.wait(5):
                exhausted.set()
        finally:
            conn.close()

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        yield f'http://127.0.0.1:{port}/v1'
    finally:
        stop.set()
        thread.join()
        listener.close()
    if not accepted.is_set() or exhausted.is_set():
        raise AssertionError('expected the call to time out while the server held the connection')


class _FakeRaw(io.RawIOBase):
    def __init__(self, data: bytes, on_read=None):
        self._buf = io.BytesIO(data)
        self._on_read = on_read

    def readable(self):
        return True

    def readinto(self, buffer):
        if self._on_read is not None:
            self._on_read()
        return self._buf.readinto(buffer)


class _FakeSocket:
    def __init__(self, events, label, on_connect, on_send, response_bytes=b'', on_read=None):
        self._events = events
        self._label = label
        self._on_connect = on_connect
        self._on_send = on_send
        self._response_bytes = response_bytes
        self._on_read = on_read
        self.timeout = None
        self.closed = False

    def settimeout(self, value):
        self.timeout = value

    def setsockopt(self, *args):
        pass

    def bind(self, address):
        pass

    def connect(self, address):
        self._events.append(('connect', self._label, address, self.timeout))
        self._on_connect(address)

    def sendall(self, data):
        self._events.append(('send', self._label, len(data), self.timeout))
        self._on_send(data)

    def makefile(self, mode):
        return io.BufferedReader(_FakeRaw(self._response_bytes, on_read=self._on_read))

    def close(self):
        self.closed = True


class RequestDeadlineTests(unittest.TestCase):
    def test_stalled_request_body_times_out_against_local_server(self):
        # Exceed kernel loopback buffers so sendall blocks when the server stops reading.
        payload = b'x' * (16 * 1024 * 1024)
        with stalled_server() as url:
            with self.assertRaises(ModelError) as caught:
                _JsonTransport(url, {}).post(payload, 0.2)
        self.assertEqual(caught.exception.code, 'TIMEOUT')

    def test_shared_deadline_across_addresses_tls_headers_body_and_read(self):
        now = [100.0]
        events = []
        sockets = []
        body = b'{"prompt":"hi"}'
        response = b'HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{"ok":true}'

        def fake_getaddrinfo(host, port, family=0, type=0):
            now[0] += 0.5
            return [
                (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', port, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', port, 0, 0)),
            ]

        def fake_socket(af, socktype, proto):
            idx = len(sockets)
            if idx == 0:
                def on_connect(_addr):
                    now[0] += 1.0
                    raise OSError(errno.ECONNREFUSED, 'refused')
                sock = _FakeSocket(events, 'addr1', on_connect, lambda _d: None)
            else:
                def on_connect(_addr):
                    now[0] += 1.0

                def on_send(_data):
                    now[0] += 0.5

                read_done = [False]

                def on_read():
                    events.append(('read', 'addr2', sock.timeout))
                    if not read_done[0]:
                        read_done[0] = True
                        now[0] += 0.5

                sock = _FakeSocket(events, 'addr2', on_connect, on_send, response, on_read=on_read)
            sockets.append(sock)
            return sock

        class FakeSSLContext:
            verify_mode = ssl.CERT_REQUIRED
            check_hostname = True

            def wrap_socket(self, sock, server_hostname=None):
                events.append(('tls', server_hostname, sock.timeout))
                now[0] += 1.5
                return sock

        with (
            mock.patch('time.monotonic', side_effect=lambda: now[0]),
            mock.patch('socket.getaddrinfo', side_effect=fake_getaddrinfo),
            mock.patch('socket.socket', side_effect=fake_socket),
            mock.patch('ssl.create_default_context', return_value=FakeSSLContext()),
        ):
            result = _JsonTransport('https://example.invalid/v1/chat/completions', {}).post(body, 8.0)

        self.assertEqual(result, {'ok': True})
        self.assertTrue(all(s.closed for s in sockets))

        connect_and_send = [e for e in events if e[0] != 'read']
        read_events = [e for e in events if e[0] == 'read']
        self.assertEqual(connect_and_send, [
            ('connect', 'addr1', ('::1', 443, 0, 0), 7.5),
            ('connect', 'addr2', ('127.0.0.1', 443, 0, 0), 6.5),
            ('tls', 'example.invalid', 5.5),
            ('send', 'addr2', mock.ANY, 4.0),
            ('send', 'addr2', len(body), 3.5),
        ])
        self.assertGreater(connect_and_send[3][2], len(body))
        self.assertTrue(read_events)
        self.assertEqual(read_events[0], ('read', 'addr2', 3.0))

    def test_exhausted_deadline_stops_before_next_step_and_closes_socket(self):
        cases = [
            ('second_address', 2.0, 2.0, 0.0, 0.0),
            ('tls_handshake', 2.0, 0.5, 1.5, 0.0),
            ('body_send', 2.0, 0.5, 0.5, 1.0),
        ]
        for name, total, connect1_cost, connect2_cost, header_cost in cases:
            with self.subTest(case=name):
                now = [50.0]
                events = []
                sockets = []

                def fake_getaddrinfo(host, port, family=0, type=0):
                    return [
                        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', port, 0, 0)),
                        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.2', port, 0, 0)),
                    ]

                def fake_socket(af, socktype, proto):
                    idx = len(sockets)
                    if idx == 0 and name == 'second_address':
                        def on_connect(_addr):
                            now[0] += connect1_cost
                            raise OSError(errno.ECONNREFUSED, 'refused')
                        sock = _FakeSocket(events, 'addr1', on_connect, lambda _d: None)
                    else:
                        def on_connect(_addr):
                            now[0] += connect1_cost if idx == 0 else connect2_cost
                            if name != 'second_address' and idx == 0:
                                now[0] += connect2_cost

                        def on_send(_data):
                            now[0] += header_cost

                        sock = _FakeSocket(events, f'addr{idx + 1}', on_connect, on_send)
                    sockets.append(sock)
                    return sock

                class FakeSSLContext:
                    verify_mode = ssl.CERT_REQUIRED
                    check_hostname = True

                    def wrap_socket(self, sock, server_hostname=None):
                        events.append(('tls', server_hostname, sock.timeout))
                        return sock

                with (
                    mock.patch('time.monotonic', side_effect=lambda: now[0]),
                    mock.patch('socket.getaddrinfo', side_effect=fake_getaddrinfo),
                    mock.patch('socket.socket', side_effect=fake_socket),
                    mock.patch('ssl.create_default_context', return_value=FakeSSLContext()),
                ):
                    with self.assertRaises(ModelError) as caught:
                        _JsonTransport('https://example.invalid/v1/chat/completions', {}).post(b'{"a":1}', total)

                self.assertEqual(caught.exception.code, 'TIMEOUT')
                self.assertTrue(all(s.closed for s in sockets))
                if name == 'second_address':
                    self.assertEqual([e[0] for e in events], ['connect'])
                elif name == 'tls_handshake':
                    self.assertEqual([e[0] for e in events], ['connect'])
                elif name == 'body_send':
                    self.assertEqual([e[0] for e in events], ['connect', 'tls', 'send'])

    def test_all_three_adapters_propagate_request_timeout(self):
        for adapter_name in ('openai-chat-tools', 'anthropic-messages', 'gemini-generate-content'):
            with self.subTest(adapter=adapter_name):
                profile = types.SimpleNamespace(
                    adapter=adapter_name,
                    base_url='http://127.0.0.1:9/v1',
                    model='fake-model',
                    auth_env=None,
                    context_cap_tokens=200000,
                    max_output_tokens=4096,
                    allowed_data_classes=['synthetic'],
                    session_expiry_hours=72,
                    timeout_seconds=1,
                )
                adapter = make_adapter(profile, None)
                with mock.patch.object(adapter._transport, 'post', side_effect=ModelError('TIMEOUT')):
                    with self.assertRaises(ModelError) as caught:
                        adapter.call(b'{}', 0.5)
                self.assertEqual(caught.exception.code, 'TIMEOUT')


if __name__ == '__main__':
    unittest.main()
