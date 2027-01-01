"""Chat reply screening with ordinary prose as the comparison text."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GatewayCase, reply, tool_call  # noqa: E402
from api_agent_gateway import adapters  # noqa: E402


PHRASE = 'blue sky'


def _call(response, phrase=PHRASE):
    adapter = adapters.OpenAIChatTools(SimpleNamespace(base_url=''), phrase)
    with mock.patch.object(adapter._transport, 'post', return_value=response):
        return adapter.call(b'{}', 5)


class ChatEchoTests(unittest.TestCase):
    def assert_refused(self, response):
        with mock.patch.object(adapters, '_contains_key', wraps=adapters._contains_key) as screen:
            with self.assertRaises(adapters.ModelError) as caught:
                _call(response)
        screen.assert_called()
        self.assertEqual(caught.exception.code, 'MALFORMED_RESPONSE')
        self.assertEqual(caught.exception.args, ('MALFORMED_RESPONSE',))

    def test_reply_fields(self):
        text = 'A blue sky today'
        for field, response in (
                ('content', reply(content=text)),
                ('model', reply(model=text)),
                ('finish_reason', reply(finish_reason=text)),
                ('id', reply(tool_call('finish', call_id=text))),
                ('name', reply(tool_call(text))),
                ('arguments', reply(tool_call('finish', summary=text)))):
            with self.subTest(field=field):
                self.assert_refused(response)

    def test_escaped_arguments(self):
        for arguments in (r'{"items":[{"text":"blue\u0020sky"}]}',
                          r'{"blue\u0020sky":1}',
                          '[' * 1500 + r'"blue\u0020sky"' + ']' * 1500):
            with self.subTest(arguments=arguments):
                call = tool_call('finish')
                call['function']['arguments'] = arguments
                self.assertNotIn(PHRASE, arguments)
                self.assert_refused(reply(call))

    def test_escaped_echo_after_first_literal(self):
        for first in (r'"clear"', r'"bad\q"', '"two\nlines"', r'"bad\q\"quote\\"'):
            with self.subTest(first=first):
                arguments = '[' + first + r',"blue\u0020sky"]'
                call = tool_call('finish')
                call['function']['arguments'] = arguments
                self.assertNotIn(PHRASE, arguments)
                self.assert_refused(reply(call))

    def test_missing_and_short_keys(self):
        for phrase in (None, 'morning'):
            with self.subTest(phrase=phrase):
                text = 'A blue sky this morning'
                self.assertEqual(_call(reply(content=text), phrase).message['content'], text)

    def test_unrelated_arguments_pass_through(self):
        for arguments in ('{"summary":"done"}', 'unfinished {',
                          r'["bad\q","clear\u0020day"]', '["two\nlines","clear\\u0020day"]',
                          r'\"' * 120000):
            with self.subTest(arguments=arguments):
                call = tool_call('finish')
                call['function']['arguments'] = arguments
                self.assertEqual(_call(reply(call)).message['tool_calls'], [call])


class ChatEchoRunTests(GatewayCase):
    def test_refused_reply_never_reaches_files(self):
        self.server.script.append(reply(content=PHRASE, model=PHRASE))
        with mock.patch.object(adapters, '_contains_key', wraps=adapters._contains_key) as screen:
            _, result, audit = self.run_task(env_extra={'GW_TEST_KEY': PHRASE})
        screen.assert_called()
        self.assert_audit_ok(audit, result)
        result_file, = Path(self.out).glob('result-*.json')
        result_bytes = result_file.read_bytes()
        self.assertIn(b'"MALFORMED_RESPONSE"', result_bytes)
        for data in (Path(audit).read_bytes(), result_bytes, self.state_bytes()):
            self.assertNotIn(PHRASE.encode(), data)
