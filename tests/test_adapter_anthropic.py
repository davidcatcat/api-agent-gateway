"""Messages API integration with the loopback server."""
import json
from unittest import mock

from helpers import GatewayCase
from api_agent_gateway.contract import Refusal, parse_profile
from api_agent_gateway.screen import Screener


def use(cid, name, **args):
    return {'type': 'tool_use', 'id': cid, 'name': name, 'input': args}


def answer(*blocks, stop='tool_use'):
    return {'type': 'message', 'role': 'assistant', 'model': 'served', 'content': list(blocks),
            'stop_reason': stop, 'usage': {'input_tokens': 2, 'cache_creation_input_tokens': 3,
                                           'cache_read_input_tokens': 5, 'output_tokens': 4}}


def finish(cid='last'):
    return answer(use(cid, 'finish', summary='Reviewed'))


class MessagesTests(GatewayCase):
    def setUp(self):
        super().setUp()
        self.profile.update(adapter='anthropic-messages', auth_env=None)
        self.write_profiles()

    def test_multiple_tools_and_resume(self):
        thinking = {'type': 'enabled', 'budget_tokens': 1024}
        self.write_profiles(request_extra={'thinking': thinking})
        reads = [use('first', 'read_file', path='src/app.py'), use('second', 'read_file', path='src/util.py')]
        self.server.script = [
            answer({'type': 'thinking', 'thinking': 'discard this thought', 'signature': 'discard this too'},
                   {'type': 'redacted_thinking', 'data': 'discard these bytes'},
                   {'type': 'text', 'text': 'Reading'}, *reads),
            finish(), finish('again')]
        code, result, audit = self.run_task()
        self.assertEqual(code, 0, result)
        self.assertEqual(result['served_model'], 'served')
        self.assertEqual(result['usage']['input_tokens'], 20)
        self.assertEqual(result['usage']['output_tokens'], 8)
        self.assert_audit_ok(audit, result)
        code, resumed, audit = self.resume(result['session_id'], self.task(findings=['Review again']))
        self.assertEqual(code, 0, resumed)
        self.assert_audit_ok(audit, resumed)
        self.assertEqual(self.server.paths, ['/v1/messages'] * 3)
        for body in self.server.requests:
            self.assertIn('coding agent', body['system'])
            self.assertEqual(body['thinking'], thinking)
            self.assertEqual(body['tool_choice'], {'type': 'auto'})
            self.assertEqual(body['max_tokens'], 4096)
            self.assertFalse(body['stream'])
            self.assertEqual(body['tools'][0]['input_schema']['type'], 'object')
            self.assertEqual(body['messages'][0]['role'], 'user')
        for body in self.server.requests[1:]:
            assistant, user = body['messages'][1:3]
            self.assertEqual(assistant['role'], 'assistant')
            self.assertEqual(assistant['content'][1:], reads)
            self.assertEqual(user['role'], 'user')
            results = user['content']
            self.assertEqual([b['type'] for b in results], ['tool_result'] * 2)
            self.assertEqual([b['tool_use_id'] for b in results], ['first', 'second'])
            self.assertIn('hello', results[0]['content'])
            self.assertIn('X = 1', results[1]['content'])
        followup = self.server.requests[-1]['messages'][-1]['content']
        self.assertEqual(followup[0]['tool_use_id'], 'last')
        self.assertIn('Review again', followup[-1]['text'])
        self.assertNotIn('discard', self.server.all_text())
        self.assertNotIn(b'discard', self.state_bytes())

    def test_length_and_refusal_ignore_calls(self):
        self.write_profiles(tool_choice='required')
        premature = use('early', 'finish', summary='premature')
        self.server.script = [answer({'type': 'text', 'text': 'cut short'}, premature, stop='max_tokens'),
                              answer(premature, stop='refusal'), finish()]
        code, result, audit = self.run_task()
        self.assertEqual(code, 0, result)
        self.assertEqual(result['summary'], 'Reviewed')
        with open(audit) as fh:
            records = [json.loads(line) for line in fh]
        self.assertEqual([r['finish_reason'] for r in records if r['type'] == 'model_call'],
                         ['length', 'content_filter', 'tool_calls'])
        self.assertNotIn(b'cut short', self.state_bytes())
        self.assertNotIn('premature', self.server.all_text())
        self.assertIn('truncated by the output limit', self.server.all_text())
        self.assertEqual(self.server.requests[0]['tool_choice'], {'type': 'any'})

    def test_empty_and_thinking_only_replies(self):
        for blocks in ([], [{'type': 'thinking', 'thinking': 'omitted'}, {'type': 'text', 'text': ''}]):
            self.server.script = [answer(*blocks, stop='end_turn'), finish()]
            code, result, _ = self.run_task()
            self.assertEqual(code, 0, result)
            messages = self.server.requests[-1]['messages']
            self.assertEqual(len(messages), 1)
            self.assertTrue(messages[0]['content'])
            for block in messages[0]['content']:
                self.assertTrue(block['text'].strip())

    def test_header_and_error_privacy(self):
        self.write_profiles(auth_env='GW_TEST_KEY')
        marker = 'a quiet afternoon'
        for item, expected in [(403, 'HTTP_403'), (302, 'HTTP_REDIRECT_REFUSED'),
                               (answer({'type': 'tool_use'}), 'MALFORMED_RESPONSE'),
                               (answer({'type': 'text', 'text': marker}, stop='end_turn'), 'MALFORMED_RESPONSE')]:
            self.server.script = [item]
            code, result, audit = self.run_task(env_extra={'GW_TEST_KEY': marker})
            self.assertEqual((code, result['code']), (4, expected))
            headers = self.server.headers[-1]
            self.assertEqual(headers['x-api-key'], marker)
            self.assertEqual(headers['anthropic-version'], '2023-06-01')
            self.assertNotIn('Authorization', headers)
            with open(audit) as fh:
                self.assertNotIn(marker, fh.read())
            self.assertNotIn(marker, json.dumps(result))
            self.assertNotIn(marker.encode(), self.state_bytes())
            self.assertNotIn(marker, self.server.all_text())

    def test_timeout(self):
        with mock.patch('http.client.HTTPConnection.request', side_effect=TimeoutError()):
            _, result, _ = self.run_task()
        self.assertEqual(result['code'], 'TIMEOUT')

    def test_final_screen_refusal(self):
        with mock.patch.object(Screener, 'residual', return_value=True) as residual:
            _, result, _ = self.run_task()
        self.assertEqual(result['code'], 'EGRESS_SCREEN_RESIDUAL')
        body = json.loads(residual.call_args.args[0])
        self.assertIn('system', body)
        self.assertIn('input_schema', body['tools'][0])
        self.assertEqual(self.server.requests, [])

    def test_reserved_fields(self):
        for field in ('system', 'model', 'messages', 'tools', 'tool_choice', 'max_tokens', 'stream'):
            profile = dict(self.profile, request_extra={field: 'override'})
            with self.assertRaises(Refusal):
                parse_profile({'schema_version': 1, 'profiles': {'fake': profile}}, 'fake')
        profile = dict(self.profile, adapter='openai-chat-tools', request_extra={'system': 'allowed'})
        parsed = parse_profile({'schema_version': 1, 'profiles': {'fake': profile}}, 'fake')
        self.assertEqual(parsed.request_extra, {'system': 'allowed'})
