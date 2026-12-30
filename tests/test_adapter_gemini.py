"""Exercise generateContent through the gateway and loopback server."""
import json
import unittest
from unittest import mock

from helpers import GatewayCase
from api_agent_gateway import adapter_gemini
from api_agent_gateway.contract import Refusal, parse_profile
from api_agent_gateway.screen import Screener
from api_agent_gateway.tools import TOOL_SCHEMAS


def answer(*parts, stop='STOP'):
    return {'modelVersion': 'served',
            'candidates': [{'finishReason': stop, 'content': {'role': 'model', 'parts': list(parts)}}],
            'usageMetadata': {'promptTokenCount': 10, 'candidatesTokenCount': 4, 'thoughtsTokenCount': 3}}


def finish():
    return answer({'functionCall': {'name': 'finish', 'args': {'summary': 'Reviewed'}}})


class GeminiUsageTests(unittest.TestCase):
    def test_thinking_only_output(self):
        reply = answer(stop='MAX_TOKENS')
        del reply['usageMetadata']['candidatesTokenCount']
        self.assertEqual(adapter_gemini._reply(reply, None).usage,
                         {'input_tokens': 10, 'output_tokens': 3})

    def test_missing_or_invalid_counts_are_unknown(self):
        usage = adapter_gemini._usage
        self.assertIsNone(usage({'promptTokenCount': 10}))
        counts = answer()['usageMetadata']
        for field in counts:
            for invalid in (None, False, -1, 1.5, '3'):
                with self.subTest(field=field, invalid=invalid):
                    self.assertIsNone(usage({**counts, field: invalid}))

    def test_single_explicit_zero_is_reported(self):
        for field in ('candidatesTokenCount', 'thoughtsTokenCount'):
            with self.subTest(field=field):
                self.assertEqual(adapter_gemini._usage({'promptTokenCount': 10, field: 0}),
                                 {'input_tokens': 10, 'output_tokens': 0})


class GeminiTests(GatewayCase):
    def setUp(self):
        super().setUp()
        self.profile.update(adapter='gemini-generate-content', auth_env=None)
        self.write_profiles()

    def test_parallel_calls_and_resume(self):
        thinking = {'thinkingBudget': 1024}
        self.write_profiles(request_extra={'generationConfig': {'thinkingConfig': thinking}, 'labels': {'a': 'b'}})
        first = {'name': 'read_file', 'id': 'local:1', 'args': {'path': 'src/app.py'}}
        second = {'name': 'read_file', 'args': {'path': 'src/util.py'}}
        self.server.script = [
            answer({'thought': True, 'text': 'discard thought'}, {'text': 'Reading'},
                   {'functionCall': first, 'thoughtSignature': 'discard signature'},
                   {'functionCall': second, 'thoughtSignature': 'discard another'}),
            finish(), finish()]
        code, result, audit = self.run_task()
        self.assertEqual(code, 0, result)
        self.assert_audit_ok(audit, result)
        self.assertEqual(result['served_model'], 'served')
        self.assertEqual(result['usage']['input_tokens'], 20)
        self.assertEqual(result['usage']['output_tokens'], 14)
        code, resumed, audit = self.resume(result['session_id'], self.task(findings=['Review again']))
        self.assertEqual(code, 0, resumed)
        self.assert_audit_ok(audit, resumed)
        self.assertEqual(self.server.paths, ['/v1/models/fake-model:generateContent'] * 3)
        for body in self.server.requests:
            self.assertIn('coding agent', body['systemInstruction']['parts'][0]['text'])
            self.assertEqual(body['generationConfig'], {'thinkingConfig': thinking, 'maxOutputTokens': 4096})
            self.assertEqual(body['labels'], {'a': 'b'})
            self.assertEqual(body['toolConfig']['functionCallingConfig']['mode'], 'AUTO')
            declarations = body['tools'][0]['functionDeclarations']
            self.assertEqual([d['parametersJsonSchema'] for d in declarations],
                             [t['function']['parameters'] for t in TOOL_SCHEMAS])
        signature = 'skip_thought_signature_validator'
        for body in self.server.requests[1:]:
            model, user = body['contents'][1:3]
            self.assertEqual(model, {'role': 'model', 'parts': [
                {'text': 'Reading'}, {'functionCall': first, 'thoughtSignature': signature},
                {'functionCall': second}]})
            self.assertEqual(user['role'], 'user')
            a, b = [p['functionResponse'] for p in user['parts']]
            self.assertEqual((a['name'], a['id'], b['name']), ('read_file', 'local:1', 'read_file'))
            self.assertNotIn('id', b)
            self.assertIn('hello', a['response']['content'])
            self.assertIn('X = 1', b['response']['content'])
        model, user = self.server.requests[-1]['contents'][-2:]
        self.assertEqual(model['parts'][0]['thoughtSignature'], signature)
        self.assertEqual(user['parts'][0]['functionResponse']['name'], 'finish')
        self.assertIn('Review again', user['parts'][-1]['text'])
        self.assertNotIn('discard', self.server.all_text())
        self.assertNotIn(b'discard', self.state_bytes())
        self.assertNotIn(signature.encode(), self.state_bytes())

    def test_truncation_and_blocked_responses(self):
        self.write_profiles(tool_choice='required')
        partial = {'functionCall': {'name': 'finish', 'args': 'unfinished'}}
        for blocked in (answer(partial, stop='SAFETY'), {'promptFeedback': {'blockReason': 'SAFETY'}}):
            self.server.script = [answer(partial, stop='MAX_TOKENS'), blocked, finish()]
            code, result, audit = self.run_task()
            self.assertEqual(code, 0, result)
            with open(audit) as fh:
                records = [json.loads(line) for line in fh]
            self.assertEqual([r['finish_reason'] for r in records if r['type'] == 'model_call'],
                             ['length', 'content_filter', 'tool_calls'])
            self.assertNotIn(b'unfinished', self.state_bytes())
            self.assertNotIn('unfinished', self.server.all_text())
            self.assertIn('truncated by the output limit', self.server.all_text())
            self.assertEqual(self.server.requests[-1]['toolConfig']['functionCallingConfig']['mode'], 'ANY')

    def test_header_and_errors(self):
        self.write_profiles(auth_env='GW_TEST_KEY')
        marker = 'a walk in the park'
        for response, expected in [(403, 'HTTP_403'), (302, 'HTTP_REDIRECT_REFUSED'),
                                   (answer({'functionCall': {}}), 'MALFORMED_RESPONSE'),
                                   (answer({'text': marker}), 'MALFORMED_RESPONSE')]:
            self.server.script = [response]
            code, result, audit = self.run_task(env_extra={'GW_TEST_KEY': marker})
            self.assertEqual((code, result['code']), (4, expected))
            self.assertEqual(self.server.headers[-1]['x-goog-api-key'], marker)
            self.assertNotIn(marker, self.server.paths[-1])
            self.assertNotIn(marker, self.server.all_text())
            self.assertNotIn(marker, json.dumps(result))
            self.assertNotIn(marker.encode(), self.state_bytes())
            with open(audit) as fh:
                self.assertNotIn(marker, fh.read())
        with mock.patch('http.client.HTTPConnection.request', side_effect=TimeoutError()):
            _, result, _ = self.run_task(env_extra={'GW_TEST_KEY': marker})
        self.assertEqual(result['code'], 'TIMEOUT')

    def test_header_value_in_model_is_refused_before_post(self):
        self.write_profiles(auth_env='GW_TEST_KEY', model='meadow')
        _, result, _ = self.run_task(env_extra={'GW_TEST_KEY': 'meadow'})
        self.assertEqual(result['code'], 'PROFILE_INVALID')
        self.assertEqual(self.server.requests, [])

    def test_final_screen_refusal(self):
        with mock.patch.object(Screener, 'residual', return_value=True) as residual:
            _, result, _ = self.run_task()
        self.assertEqual(result['code'], 'EGRESS_SCREEN_RESIDUAL')
        body = json.loads(residual.call_args.args[0])
        self.assertIn('contents', body)
        self.assertIn('functionDeclarations', body['tools'][0])
        self.assertEqual(self.server.requests, [])

    def test_profile_boundaries(self):
        def parse(**changes):
            return parse_profile({'schema_version': 1, 'profiles': {'fake': dict(self.profile, **changes)}}, 'fake')

        for model in ('../other', '//example.invalid', 'm:other', 'm?x', 'm#x', 'm%2Fother', '..'):
            with self.assertRaises(Refusal):
                parse(model=model)
        for field in ('contents', 'tools', 'toolConfig', 'tool_config', 'systemInstruction', 'system_instruction'):
            with self.assertRaises(Refusal):
                parse(request_extra={field: {}})
        for field in ('generationConfig', 'generation_config'):
            for limit in ('maxOutputTokens', 'max_output_tokens'):
                with self.assertRaises(Refusal):
                    parse(request_extra={field: {limit: 1}})
        extra = {'contents': [], 'generationConfig': {'maxOutputTokens': 1}}
        self.assertEqual(parse(adapter='openai-chat-tools', request_extra=extra).request_extra, extra)
