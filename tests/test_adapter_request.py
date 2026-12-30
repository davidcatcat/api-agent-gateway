"""Offline checks of the complete request at the HTTP boundary."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api_agent_gateway.adapters import OpenAIChatTools  # noqa: E402
from api_agent_gateway.agent import AgentLoop  # noqa: E402
from api_agent_gateway.audit import canonical, sha256_hex  # noqa: E402
from api_agent_gateway.contract import BUDGET_EXCEEDED, POLICY_REFUSED  # noqa: E402
from api_agent_gateway.screen import Screener  # noqa: E402
from api_agent_gateway.tools import COMMAND_SCHEMA, TOOL_SCHEMAS  # noqa: E402


class AdapterRequestTests(unittest.TestCase):
    def run_turn(self, commands, extra, screen):
        task = SimpleNamespace(allow_commands=commands, budgets={
            'max_turns': 1, 'max_wall_seconds': 60, 'max_sent_bytes': 100_000})
        profile = SimpleNamespace(
            base_url='http://127.0.0.1:9/v1', model='example', tool_choice='required',
            request_extra=extra, max_output_tokens=64, context_cap_tokens=100_000,
            timeout_seconds=5)
        history = {'system': 'Instructions', 'contract': 'Review', 'summary': 'Earlier work',
                   'groups': [[{'role': 'user', 'content': 'Résumé'}]]}
        audit = mock.Mock()
        loop = AgentLoop(task=task, profile=profile, executor=None, adapter=OpenAIChatTools(profile, None),
                         audit=audit, screener=screen, history=history, clock=lambda: 0.0,
                         persist=lambda hist: None)
        with mock.patch('http.client.HTTPConnection') as connection:
            conn = connection.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read1.side_effect = [b'{"choices":[{"message":{"content":"ok"}}]}', b'']
            outcome = loop.run()
        return outcome, conn.request, audit

    def test_chat_request_bytes(self):
        for commands in (False, True):
            for extra in ({}, {'temperature': 0.25}):
                with self.subTest(commands=commands, extra=extra):
                    expected = canonical({
                        'model': 'example',
                        'messages': [{'role': 'system', 'content': 'Instructions'},
                                     {'role': 'user', 'content': 'Review'},
                                     {'role': 'user', 'content': 'Earlier work'},
                                     {'role': 'user', 'content': 'Résumé'}],
                        'tools': TOOL_SCHEMAS + ([COMMAND_SCHEMA] if commands else []),
                        'tool_choice': 'required', 'max_tokens': 64, 'stream': False, **extra})
                    outcome, request, audit = self.run_turn(commands, extra, Screener())
                    self.assertEqual((outcome.status, outcome.code), (BUDGET_EXCEEDED, 'TURN_BUDGET_EXCEEDED'))
                    request.assert_called_once_with('POST', '/v1/chat/completions',
                                                    body=expected, headers=mock.ANY)
                    self.assertEqual(outcome.budget_used['sent_bytes'], len(expected))
                    self.assertEqual(outcome.budget_used['input_tokens'], (len(expected) + 3) // 4)
                    record = audit.append.call_args.kwargs
                    self.assertEqual(record['request_bytes'], len(expected))
                    self.assertEqual(record['request_sha256'], sha256_hex(expected))

    def test_screened_extra_reaches_transport_unchanged(self):
        screen = mock.Mock(wraps=Screener())
        screen.obj.side_effect = lambda body: (dict(body, label='checked'), 1)
        _, request, audit = self.run_turn(False, {'label': 'original'}, screen)
        body = screen.obj.call_args.args[0]
        self.assertEqual(body['label'], 'original')
        expected = canonical(dict(body, label='checked'))
        screen.residual.assert_called_once_with(expected.decode('ascii'))
        self.assertEqual(request.call_args.kwargs['body'], expected)
        self.assertEqual(audit.append.call_args.kwargs['redactions'], 1)
        self.assertEqual(audit.append.call_args.kwargs['request_sha256'], sha256_hex(expected))

    def test_residual_prevents_send(self):
        screen = mock.Mock(wraps=Screener())
        screen.residual.return_value = True
        outcome, request, _ = self.run_turn(False, {'temperature': 0.25}, screen)
        self.assertEqual((outcome.status, outcome.code), (POLICY_REFUSED, 'EGRESS_SCREEN_RESIDUAL'))
        request.assert_not_called()
        self.assertEqual(outcome.budget_used['sent_bytes'], 0)


if __name__ == '__main__':
    unittest.main()
