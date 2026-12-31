"""Check the next request after compacting stored exchanges, without a provider."""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api_agent_gateway.agent import AgentLoop, new_history  # noqa: E402
from api_agent_gateway.audit import canonical  # noqa: E402
from api_agent_gateway.contract import DONE  # noqa: E402
from api_agent_gateway.screen import Screener  # noqa: E402
from api_agent_gateway.tools import ToolExecutor  # noqa: E402


def _call(label, name, **args):
    return {'id': label, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(args)}}


def _exchange(call, result):
    return [{'role': 'assistant', 'content': None, 'tool_calls': [call]},
            {'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps(result)}]


def _read(label, path, partial=False):
    return _exchange(_call(label, 'read_file', path=path, max_lines=100),
                     {'path': path, 'content': (label + ' example line\n') * 100,
                      'start_line': 1, 'end_line': 100, 'total_lines': 200 if partial else 100,
                      'truncated': partial})


class WriteFileCompactionTests(unittest.TestCase):
    def check_request(self, groups, expected, write_paths=('src/app.py', 'tests/')):
        task = SimpleNamespace(task_id='example', goal='Update the example.', acceptance=[],
                               read_paths=['src/', 'tests/'], write_paths=list(write_paths), findings=[],
                               budgets={'max_turns': 2, 'max_wall_seconds': 60,
                                        'max_sent_bytes': 100000, 'max_tool_result_bytes': 10000})
        history = new_history(task)
        profile = SimpleNamespace(max_output_tokens=64, timeout_seconds=5)
        adapter = Mock()
        adapter.build_request.side_effect = lambda messages, tools, limit: {'messages': messages}
        adapter.call.return_value = SimpleNamespace(
            served_model='example', usage=None, finish_reason='tool_calls',
            message={'role': 'assistant', 'content': None,
                     'tool_calls': [_call('done', 'finish', summary='Finished.')]})
        audit = Mock()
        loop = AgentLoop(task=task, profile=profile, executor=ToolExecutor(None, 10000),
                         adapter=adapter, audit=audit, screener=Screener(), history=history,
                         clock=lambda: 0.0, persist=lambda history: None)
        # Leave room for the summary but not another file result.
        history['groups'] = expected
        profile.context_cap_tokens = loop._estimate(canonical(loop._body(64))) + 64 + 128
        history['groups'] = list(groups)
        outcome = loop.run()
        self.assertEqual((outcome.status, outcome.code), (DONE, None))
        adapter.call.assert_called_once()
        data = adapter.call.call_args.args[0]
        self.assertLessEqual(loop._estimate(data) + 64, profile.context_cap_tokens)
        messages = json.loads(data)['messages']
        self.assertIn('EARLIER CONVERSATION', messages[2]['content'])
        self.assertEqual(messages[3:], [msg for group in expected for msg in group])
        self.assertNotIn('example line', str(audit.append.call_args_list))

    def test_early_read_survives_older_reference_reads(self):
        app = _read('app', 'src/app.py')
        first = _read('first', 'src/a.py')
        second = _read('second', 'src/b.py')
        recent = _read('recent', 'src/c.py')
        last = _read('last', 'src/d.py')
        self.check_request([app, first, second, recent, last], [app, recent, last])

    def test_preferred_reads_also_go_oldest_first(self):
        app = _read('app', 'src/app.py')
        test = _read('test', 'tests/unit/app.py')
        other = _read('other', 'src/a.py')
        last = _read('last', 'src/b.py')
        self.check_request([app, test, other, last], [test, last])
        self.check_request([app, test, other, last], [last])

    def test_only_latest_successful_range_is_preferred(self):
        old = _read('old', 'src/app.py')
        current = _read('current', 'src/app.py', partial=True)
        refused = _exchange(_call('failed', 'read_file', path='src/app.py'), {'error': 'RESULT_TOO_LARGE'})
        other = _read('other', 'src/a.py')
        last = _read('last', 'src/b.py')
        self.check_request([old, other, current, last], [other, current, last])
        self.check_request([old, current, other, last], [current, last])
        self.check_request([current, refused, other, last], [current, last])

    def test_edit_invalidates_read_even_in_newest_exchange(self):
        app = _read('app', 'src/app.py')
        other = _read('other', 'src/a.py')
        edit = _exchange(_call('edit', 'apply_edit', path='src/app.py', old='a', new='b'),
                         {'ok': True, 'path': 'src/app.py'})
        self.check_request([app, other, edit], [other, edit])

    def test_read_only_keeps_chronological_eviction(self):
        app = _read('app', 'src/app.py')
        other = _read('other', 'src/a.py')
        last = _read('last', 'src/b.py')
        self.check_request([app, other, last], [other, last], write_paths=())
