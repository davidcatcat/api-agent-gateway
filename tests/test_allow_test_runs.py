"""Test-run permission through the task, authorization and command paths."""
import json
from pathlib import Path
from unittest.mock import patch

from helpers import GatewayCase, reply, tool_call
from api_agent_gateway.agent import COMMAND_PROMPT
from api_agent_gateway.command_test_guard import PROMPT_RULE, REFUSAL_CODE, REFUSAL_MESSAGE
from api_agent_gateway.screen import Screener


class AllowTestRunsTests(GatewayCase):
    def test_enabled_runs_unittest_and_omits_only_test_rule(self):
        Path(self.repo, 'tests/test_sample.py').write_text(
            'import unittest\n'
            'class Sample(unittest.TestCase):\n'
            '    def test_sample(self):\n'
            '        print("sample ran")\n')
        command = 'python3 -m unittest discover -s tests -p test_sample.py'
        self.server.script = [reply(tool_call('run_command', command=command))]
        code, result, audit = self.run_task(self.task(allow_commands=True, allow_test_runs=True))
        self.assertEqual(code, 0)
        self.assertEqual(result['commands'], [command])
        first, second = self.server.requests
        self.assertEqual(first['messages'][0]['content'], COMMAND_PROMPT.replace(PROMPT_RULE, ''))
        outcome = json.loads(second['messages'][-1]['content'])
        self.assertEqual(outcome['exit_code'], 0)
        self.assertIn('sample ran', outcome['output'])
        self.assert_audit_ok(audit, result)

    @patch('api_agent_gateway.cli.Screener', wraps=Screener)
    def test_false_keeps_prompt_refusal_and_original_authorization(self, screen):
        task = self.task(allow_commands=True)
        self.server.script = [reply(tool_call('run_command', command='python3 -m unittest'))]
        code, result, _ = self.run_task(dict(task, allow_test_runs=False), auth=self.auth_for(None, task))
        self.assertEqual(code, 0)
        screen.assert_called_once()
        self.assertEqual(result['commands'], [])
        first, second = self.server.requests
        self.assertEqual(first['messages'][0]['content'], COMMAND_PROMPT)
        self.assertEqual(json.loads(second['messages'][-1]['content']),
                         {'error': REFUSAL_CODE, 'message': REFUSAL_MESSAGE})

    @patch('api_agent_gateway.cli.Screener', wraps=Screener)
    def test_existing_authorization_and_session_cannot_enable_tests(self, screen):
        task = self.task(allow_commands=True)
        enabled = dict(task, allow_test_runs=True)
        self.server.script = [reply(tool_call('finish', summary='done'))]
        code, result, _ = self.run_task(task)
        self.assertEqual(code, 0)
        _, refused, _ = self.run_task(enabled, auth=self.auth_for(None, task))
        self.assertEqual(refused['code'], 'RUN_AUTHORIZATION_INVALID')
        _, refused, _ = self.resume(result['session_id'], enabled)
        self.assertEqual(refused['code'], 'SESSION_SCOPE_CHANGED')
        screen.assert_called_once()
        self.assertEqual(len(self.server.requests), 1)

    @patch('api_agent_gateway.cli.Screener', wraps=Screener)
    def test_invalid_permissions_refused_before_screening(self, screen):
        invalid = [self.task(allow_test_runs=True), self.task(allow_commands=False, allow_test_runs=True)]
        invalid.extend(dict(self.task(allow_commands=True), allow_test_runs=value)
                       for value in (None, 0, 1, 'true', [], {}))
        for task in invalid:
            with self.subTest(task=task):
                _, result, _ = self.run_task(task)
                self.assertEqual(result['code'], 'TASK_INVALID')
        screen.assert_not_called()
        self.assertEqual(self.server.requests, [])
