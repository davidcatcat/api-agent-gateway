"""Check file screening across the JSON boundary using harmless prose."""
import json
import re
from unittest import mock

import test_adapter_anthropic as anthropic
import test_adapter_gemini as gemini
from helpers import GatewayCase, reply, tool_call
from api_agent_gateway.authorize import _format_summary
from api_agent_gateway.contract import parse_profile, parse_task
from api_agent_gateway.screen import PLACEHOLDER, Screener


class ProseScreener(Screener):
    """Add markers that depend on unescaped quotes and line boundaries."""

    def __init__(self, literals):
        super().__init__([*literals, '"blue sky"', '"green hill"', 'sunshine'])

    def text(self, value):
        value, count = super().text(value)
        value, lines = re.subn(r'(?m)^quiet river$', PLACEHOLDER, value)
        return value, count + lines


class FileResultTests(GatewayCase):
    files = {
        **GatewayCase.files,
        'src/view.py': 'title = "blue sky"\n',
        'src/view.json': '{"title": "green hill"}\n',
        'src/verse.txt': 'first verse\nquiet river\nlast verse\n',
        'src/long.txt': 'sunshine ' * 40,
    }

    def check_format(self, adapter, answer, finish):
        self.write_profiles(adapter=adapter, auth_env=None)
        calls = []
        for path, pattern in [('src/view.py', 'title'), ('src/view.json', 'title'),
                              ('src/verse.txt', 'river')]:
            calls.append(('read_file', dict(path=path, start_line=2 if pattern == 'river' else 1)))
            calls.append(('grep', dict(path=path, pattern=pattern)))
        calls.append(('read_file', dict(path='src/app.py')))
        self.server.script = [answer(calls), finish]
        with mock.patch('api_agent_gateway.cli.Screener', ProseScreener):
            code, result, audit = self.run_task()
        self.assertEqual(code, 0, result)
        self.assert_audit_ok(audit, result)
        wire = self.server.all_text()
        state = self.state_bytes()
        for phrase in ('blue sky', 'green hill', 'quiet river'):
            self.assertNotIn(phrase, wire)
            self.assertNotIn(phrase.encode(), state)
        # The system prompt itself also mentions the placeholder.
        body = self.server.requests[-1]
        if adapter == 'gemini-generate-content':
            results = [p['functionResponse']['response'] for p in body['contents'][-1]['parts']]
        elif adapter == 'anthropic-messages':
            results = [json.loads(b['content']) for b in body['messages'][-1]['content']]
        else:
            results = [json.loads(m['content']) for m in body['messages'] if m['role'] == 'tool']
        self.assertEqual([json.dumps(r).count(PLACEHOLDER) for r in results], [1] * 6 + [0])
        self.assertEqual(results[-1]['content'], self.files['src/app.py'])
        self.assertGreaterEqual(state.count(PLACEHOLDER.encode()), 7)
        for path, original in self.files.items():
            self.assertEqual(self.read(path), original)
        with open(audit) as fh:
            records = [json.loads(line) for line in fh]
        self.assertEqual([r['redactions'] for r in records if r['type'] == 'tool'
                          and r['tool'] in ('read_file', 'grep')], [1] * 6 + [0])

    def test_openai(self):
        def answer(calls):
            return reply(*(tool_call(name, **args) for name, args in calls))

        self.check_format('openai-chat-tools', answer, reply(tool_call('finish', summary='done')))

    def test_anthropic(self):
        def answer(calls):
            return anthropic.answer(*(anthropic.use(f'call{i}', name, **args)
                                      for i, (name, args) in enumerate(calls)))

        self.check_format('anthropic-messages', answer, anthropic.finish())

    def test_gemini(self):
        def answer(calls):
            return gemini.answer(*({'functionCall': {'name': name, 'args': args}} for name, args in calls))

        self.check_format('gemini-generate-content', answer, gemini.finish())

    def test_expansion_returns_tool_errors_and_run_continues(self):
        task = self.task()
        task['budgets']['max_tool_result_bytes'] = 700
        self.server.script = [
            reply(tool_call('read_file', path='src/long.txt'),
                  tool_call('grep', path='src/long.txt', pattern='shine')),
            reply(tool_call('finish', summary='done')),
        ]
        with mock.patch('api_agent_gateway.cli.Screener', ProseScreener):
            code, result, audit = self.run_task(task)
        self.assertEqual(code, 0, result)
        messages = self.server.requests[-1]['messages']
        self.assertEqual([json.loads(m['content'])['error'] for m in messages if m['role'] == 'tool'],
                         ['RESULT_TOO_LARGE'] * 2)
        with open(audit) as fh:
            records = [json.loads(line) for line in fh]
        self.assertEqual([r['redactions'] for r in records if r.get('code') == 'RESULT_TOO_LARGE'],
                         [40, 40])

    def test_authorization_distinguishes_shell_and_tests(self):
        with open(self.profiles_path) as fh:
            profile = parse_profile(json.load(fh), 'fake')
        for enabled in (False, True):
            obj = self.task(allow_commands=True, allow_test_runs=enabled)
            task = parse_task(obj, json.dumps(obj).encode())
            summary = _format_summary(task, profile, None)
            self.assertIn('Shell commands: allowed', summary)
            self.assertIn('Test runs:      ' + ('allowed' if enabled else 'not allowed'), summary)
