"""Model adapters for Chat Completions, Messages and generateContent.

The HTTP client uses ``http.client`` directly: no ambient proxies, no
redirects, TLS verification on, and plain HTTP only to loopback hosts.
"""
from __future__ import annotations

import errno
import http.client
import io
import json
import socket
import ssl
import time
from dataclasses import dataclass
from functools import partial
from typing import Any, Optional
from urllib.parse import urlsplit

from .contract import Profile

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_TOOL_CALLS = 16


class ModelError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class ModelReply:
    message: dict
    served_model: str
    usage: Optional[dict]
    finish_reason: Optional[str]
    reasoning_bytes: int = 0


def _reasoning_bytes(msg: Any) -> int:
    """Size of the provider's reasoning field, if any; its text is never kept."""
    if not isinstance(msg, dict):
        return 0
    total = 0
    for key in ('reasoning_content', 'reasoning'):
        value = msg.get(key)
        if isinstance(value, str):
            total += len(value.encode('utf-8'))
    return total


def _contains_key(value: object, api_key: str) -> bool:
    return isinstance(value, str) and api_key in value


def _check_arguments(arguments: str, api_key: str) -> None:
    if _contains_key(arguments, api_key):
        raise ModelError('MALFORMED_RESPONSE')
    if '\\' not in arguments:
        return
    # Decode string literals independently so nesting and duplicate names
    # cannot hide an echo. Argument validation stays with the tool handler.
    end = 0
    while (start := arguments.find('"', end)) != -1:
        # Pair quotes even for invalid escapes. Skip each backslash and its
        # partner together so escaped quotes never start another scan.
        end = start + 1
        while end < len(arguments) and arguments[end] != '"':
            end += 2 if arguments[end] == '\\' else 1
        if end >= len(arguments):
            return
        end += 1
        # Keep decode error location calculations local to this literal.
        try:
            value, _ = json.decoder.scanstring(arguments[start:end], 1)
        except ValueError:
            continue
        if _contains_key(value, api_key):
            raise ModelError('MALFORMED_RESPONSE')


def _clean_message(msg: Any, api_key: Optional[str] = None) -> dict:
    if not isinstance(msg, dict):
        raise ModelError('MALFORMED_RESPONSE')
    content = msg.get('content')
    if content is not None and not isinstance(content, str):
        raise ModelError('MALFORMED_RESPONSE')
    if api_key and _contains_key(content, api_key):
        raise ModelError('MALFORMED_RESPONSE')
    out: dict = {'role': 'assistant', 'content': content}
    calls = msg.get('tool_calls')
    if calls:
        if not isinstance(calls, list):
            raise ModelError('MALFORMED_RESPONSE')
        clean = []
        for call in calls[:MAX_TOOL_CALLS * 4]:
            if not isinstance(call, dict):
                raise ModelError('MALFORMED_RESPONSE')
            fn = call.get('function')
            cid = call.get('id')
            if (not isinstance(cid, str) or not cid or len(cid) > 256 or not isinstance(fn, dict)
                    or not isinstance(fn.get('name'), str) or not isinstance(fn.get('arguments', ''), str)):
                raise ModelError('MALFORMED_RESPONSE')
            if api_key:
                if _contains_key(cid, api_key) or _contains_key(fn['name'], api_key):
                    raise ModelError('MALFORMED_RESPONSE')
                _check_arguments(fn.get('arguments', ''), api_key)
            clean.append({'id': cid, 'type': 'function',
                          'function': {'name': fn['name'][:128], 'arguments': fn.get('arguments') or ''}})
        out['tool_calls'] = clean
    return out


def _usage(raw: Any) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    pt, ct = raw.get('prompt_tokens'), raw.get('completion_tokens')
    if type(pt) is not int or type(ct) is not int or pt < 0 or ct < 0:
        return None
    return {'input_tokens': pt, 'output_tokens': ct}


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ModelError('TIMEOUT')
    return remaining


class _DeadlineReader(io.RawIOBase):
    """Limit each socket read, including repeated reads inside readline()."""

    def __init__(self, raw, sock, deadline: float):
        self._raw = raw
        self._sock = sock
        self._deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        self._sock.settimeout(_remaining(self._deadline))
        return self._raw.readinto(buffer)

    def close(self):
        try:
            self._raw.close()
        finally:
            super().close()


class _DeadlineResponse(http.client.HTTPResponse):
    def __init__(self, sock, *args, deadline: float, **kwargs):
        super().__init__(sock, *args, **kwargs)
        # Before begin() parses the status, put the deadline below buffering.
        # Keep the original socket file alive even when getresponse() hands
        # ownership of a Connection: close response to the caller.
        self.fp = io.BufferedReader(_DeadlineReader(self.fp.detach(), sock, deadline))


def _create_connection(address, deadline: float, source_address=None):
    host, port = address
    last_exc = None
    for af, socktype, proto, _canonname, sa in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        rem = _remaining(deadline)
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            sock.settimeout(rem)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as exc:
            last_exc = exc
            if sock is not None:
                sock.close()
        except BaseException:
            if sock is not None:
                sock.close()
            raise
    if last_exc is not None:
        raise last_exc
    raise OSError('getaddrinfo returns an empty list')


class _DeadlineSSLContext:
    def __init__(self, context, deadline: float):
        self._context = context
        self._deadline = deadline

    def wrap_socket(self, sock, *args, **kwargs):
        sock.settimeout(_remaining(self._deadline))
        return self._context.wrap_socket(sock, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._context, name)


def _attach_deadline(conn, deadline: float) -> None:
    if hasattr(conn, '_create_connection'):
        conn._create_connection = lambda address, _timeout=None, source_address=None: _create_connection(
            address, deadline, source_address)
    context = getattr(conn, '_context', None)
    if context is not None:
        conn._context = _DeadlineSSLContext(context, deadline)
    orig_send = getattr(conn, 'send', None)
    if callable(orig_send):
        def _deadline_send(data):
            if getattr(conn, 'sock', None) is None and getattr(conn, 'auto_open', False):
                conn.connect()
            sock = getattr(conn, 'sock', None)
            if sock is not None and hasattr(sock, 'settimeout'):
                sock.settimeout(_remaining(deadline))
            return orig_send(data)
        conn.send = _deadline_send


class _JsonTransport:
    """Post already screened bytes and return the decoded JSON object."""

    def __init__(self, url: str, headers: dict[str, str]):
        self._headers = headers
        parts = urlsplit(url)
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port
        self._path = parts.path

    def post(self, body_bytes: bytes, timeout: float) -> dict:
        if self._scheme == 'https':
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self._host, self._port, timeout=timeout, context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=timeout)
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json', **self._headers}
        resp = None
        try:
            deadline = time.monotonic() + timeout
            _remaining(deadline)
            _attach_deadline(conn, deadline)
            conn.request('POST', self._path, body=body_bytes, headers=headers)
            _remaining(deadline)
            if getattr(conn, 'sock', None) is not None:
                conn.response_class = partial(_DeadlineResponse, deadline=deadline)
            resp = conn.getresponse()
            status = resp.status
            _remaining(deadline)
            chunks, total = [], 0
            while True:
                chunk = resp.read1(65536)
                _remaining(deadline)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    break
            data = b''.join(chunks)
        except (OSError, http.client.HTTPException) as exc:
            # Network timeout first: an errno of ETIMEDOUT is a timeout at the socket layer.
            if getattr(exc, 'errno', None) == errno.ETIMEDOUT:
                code = 'NETWORK_TIMEOUT'
            # Then plain timeouts, then any other transport failure.
            elif isinstance(exc, TimeoutError) or 'timed out' in str(exc):
                code = 'TIMEOUT'
            else:
                code = 'TRANSPORT_ERROR'
            raise ModelError(code) from exc
        finally:
            try:
                if resp is not None and hasattr(resp, 'close'):
                    resp.close()
            finally:
                conn.close()
        if 300 <= status < 400:
            raise ModelError('HTTP_REDIRECT_REFUSED')
        if status != 200:
            raise ModelError(f'HTTP_{status}')
        if len(data) > MAX_RESPONSE_BYTES:
            raise ModelError('RESPONSE_TOO_LARGE')
        try:
            obj = json.loads(data.decode('utf-8'))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ModelError('MALFORMED_RESPONSE') from exc
        if not isinstance(obj, dict):
            raise ModelError('MALFORMED_RESPONSE')
        return obj


class OpenAIChatTools:
    name = 'openai-chat-tools'

    def __init__(self, profile: Profile, api_key: Optional[str]):
        self.profile = profile
        self._echo_key = api_key if api_key and len(api_key) >= 8 else None
        headers = {'Authorization': 'Bearer ' + api_key} if api_key else {}
        self._transport = _JsonTransport(profile.base_url + '/chat/completions', headers)

    def build_request(self, messages: list[dict], tools: list[dict], max_tokens: int) -> dict:
        """Session messages and tool schemas already match the chat format."""
        body = {'model': self.profile.model, 'messages': messages, 'tools': tools,
                'tool_choice': self.profile.tool_choice, 'max_tokens': max_tokens, 'stream': False}
        body.update(self.profile.request_extra)
        return body

    def call(self, body_bytes: bytes, timeout: float) -> ModelReply:
        obj = self._transport.post(body_bytes, timeout)
        choices = obj.get('choices')
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ModelError('MALFORMED_RESPONSE')
        served = obj.get('model')
        reason = choices[0].get('finish_reason')
        if self._echo_key and (_contains_key(served, self._echo_key) or _contains_key(reason, self._echo_key)):
            raise ModelError('MALFORMED_RESPONSE')
        served = served[:200] if isinstance(served, str) and served else 'UNKNOWN'
        raw_message = choices[0].get('message')
        return ModelReply(_clean_message(raw_message, self._echo_key), served, _usage(obj.get('usage')),
                          reason if isinstance(reason, str) else None, _reasoning_bytes(raw_message))


def make_adapter(profile: Profile, api_key: Optional[str]):
    if profile.adapter == 'openai-chat-tools':
        return OpenAIChatTools(profile, api_key)
    if profile.adapter == 'anthropic-messages':
        from .adapter_anthropic import AnthropicMessages
        return AnthropicMessages(profile, api_key)
    if profile.adapter == 'gemini-generate-content':
        from .adapter_gemini import GeminiGenerateContent
        return GeminiGenerateContent(profile, api_key)
    # ``text-tools`` is refused at profile parse time in phase 1.
    raise NotImplementedError('text-tools adapter is not implemented in phase 1')
