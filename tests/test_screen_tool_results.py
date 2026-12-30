"""Exercise file screening through the gateway with ordinary editorial markers."""
import json
import time
from unittest.mock import patch

from helpers import GatewayCase, reply, tool_call
import test_adapter_anthropic as anthropic
import test_adapter_gemini as gemini
from api_agent_gateway.authorize import _format_summary
from api_agent_gateway.contract import parse_profile, parse_task
from api_agent_gateway.screen import PLACEHOLDER, Screener
from api_agent_gateway.sessions import Store


_real_text = Screener.text


def screen_markers(self, text):
    # Extend the real screen with harmless matches that require intact quotes
    # or a whole line. JSON escaping or clipping first must break these matches.
    text, count = _real_text(self, text)
    for marker in ('"draft heading"', '"draft caption"', '"draft subtitle"'):
        count += text.count(marker)
        text = text.replace(marker, f'"{PLACEHOLDER}"')
    if text.rstrip('\n') == 'draft paragraph':
        return text.replace('draft paragraph', PLACEHOLDER), count + 1
    return text, count


def response(adapter, calls):
    if adapter == 'anthropic-messages':
        return anthropic.answer(*(anthropic.use(f'item{i}', name, **args)
                                  for i, (name, args) in enumerate(calls)))
    if adapter == 'gemini-generate-content':
        return gemini.answer(*({'functionCall': {'name': name, 'args': args}}
                               for name, args in calls))
    return reply(*(tool_call(name, **args) for name, args in calls))


def results(adapter, body):
    if adapter == 'anthropic-messages':
        return [json.loads(block['content']) for block in body['messages'][-1]['content']]
    if adapter == 'gemini-generate-content':
        return [part['functionResponse']['response'] for part in body['contents'][-1]['parts']]
    return [json.loads(m['content']) for m in body['messages'] if m['role'] == 'tool']


class FileScreenTests(GatewayCase):
    prefix = ' ' * 290
    files = {
        **GatewayCase.files,
        'src/title.txt': 'title = "draft heading"\n',
        'src/image.json': '{"caption": "draft caption"}\n',
        'src/page.txt': 'first\ndraft paragraph\nlast\n',
        'src/long.txt': prefix + '"draft subtitle"\n',
        'src/note.txt': prefix + 'blue meadow\n',
        'src/growth.txt': 'blue meadow\n' * 60,
    }

    @patch.object(Screener, 'text', screen_markers)
    def check_files(self, adapter):
        self.write_profiles(adapter=adapter)
        cases = [
            ('src/title.txt', 'draft', f'title = "{PLACEHOLDER}"\n'),
            ('src/image.json', 'draft', '{"caption": "' + PLACEHOLDER + '"}\n'),
            ('src/page.txt', 'draft', PLACEHOLDER + '\n'),
            ('src/long.txt', 'draft', self.prefix + f'"{PLACEHOLDER}"\n'),
            ('src/note.txt', 'meadow', self.prefix + PLACEHOLDER + '\n'),
            ('src/util.py', 'X', self.files['src/util.py']),
        ]
        calls = []
        for path, pattern, _ in cases:
            bounds = {'start_line': 2, 'max_lines': 1} if path == 'src/page.txt' else {}
            calls.append(('read_file', {'path': path, **bounds}))
            calls.append(('grep', {'path': path, 'pattern': pattern}))
        self.server.script = [response(adapter, calls), response(adapter, [('finish', {'summary': 'ok'})])]
        code, result, audit = self.run_task(env_extra={'GW_TEST_KEY': 'blue meadow'})
        self.assertEqual(code, 0, result)
        sent = results(adapter, self.server.requests[1])
        history = Store(self.state, clock=time.time).load_history(result['session_id'])
        stored = [json.loads(m['content']) for group in history['groups'] for m in group if m['role'] == 'tool']
        self.assertEqual(len(sent), len(calls))
        self.assertEqual(stored[:len(calls)], sent)
        for i, (path, _, expected) in enumerate(cases):
            self.assertEqual(sent[2 * i]['content'], expected)
            self.assertEqual([m['text'] for m in sent[2 * i + 1]['matches']], [expected.rstrip('\n')[:300]])
            self.assertEqual(self.read(path), self.files[path])
        with open(audit) as fh:
            events = [json.loads(line) for line in fh]
        counts = [e['redactions'] for e in events if e['type'] == 'tool' and e['tool'] in ('read_file', 'grep')]
        self.assertEqual(counts, [1] * 10 + [0, 0])

    def test_chat(self):
        self.check_files('openai-chat-tools')

    def test_messages(self):
        self.check_files('anthropic-messages')

    def test_generate_content(self):
        self.check_files('gemini-generate-content')

    def test_growth_stays_within_budget(self):
        task = self.task()
        task['budgets']['max_tool_result_bytes'] = 1024
        path = 'src/growth.txt'
        self.server.script = [reply(tool_call('read_file', path=path),
                                    tool_call('grep', path=path, pattern='meadow', max_results=60)),
                              reply(tool_call('finish', summary='ok'))]
        code, result, _ = self.run_task(task, env_extra={'GW_TEST_KEY': 'blue meadow'})
        self.assertEqual(code, 0, result)
        read, grep = results('openai-chat-tools', self.server.requests[1])
        self.assertEqual(read.get('error'), 'RESULT_TOO_LARGE')
        self.assertTrue(grep['truncated'])
        self.assertTrue(grep['matches'])
        for match in grep['matches']:
            self.assertEqual(match['text'], PLACEHOLDER)

    def test_authorization_displays_both_permissions(self):
        with open(self.profiles_path) as fh:
            profile = parse_profile(json.load(fh), 'fake')
        for shell, tests in ((False, False), (True, False), (True, True)):
            data = self.task(allow_commands=shell, allow_test_runs=tests)
            task = parse_task(data, json.dumps(data).encode())
            summary = _format_summary(task, profile, None)
            self.assertIn('Shell commands: ' + ('allowed' if shell else 'not allowed'), summary)
            self.assertIn('Test runs:      ' + ('allowed' if tests else 'not allowed'), summary)
