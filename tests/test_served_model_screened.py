"""The audit and result share the screened model name from each reply."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from api_agent_gateway import adapter_anthropic, adapter_gemini
from api_agent_gateway.adapters import ModelError, OpenAIChatTools
from api_agent_gateway.agent import AgentLoop, new_history
from api_agent_gateway.screen import PLACEHOLDER, Screener


class ServedModelTests(unittest.TestCase):
    def test_model_name_in_audit_and_result(self):
        task = SimpleNamespace(
            task_id='synthetic-task', goal='Review notes.', acceptance=['Notes reviewed.'],
            read_paths=['src/'], write_paths=[], findings=[],
            budgets={'max_turns': 1, 'max_wall_seconds': 60,
                     'max_tool_result_bytes': 4096, 'max_sent_bytes': 1_000_000})
        profile = SimpleNamespace(
            model='requested-model', base_url='', tool_choice='auto', request_extra={},
            max_output_tokens=64, context_cap_tokens=100_000, timeout_seconds=5)
        for fields, expected in (
                ({'model': 'model blue meadow'}, 'model ' + PLACEHOLDER),
                ({'model': 'ordinary-model'}, 'ordinary-model'),
                ({}, 'UNKNOWN')):
            with self.subTest(fields=fields):
                with patch('api_agent_gateway.adapters._JsonTransport') as transport:
                    transport.return_value.post.return_value = {
                        **fields, 'choices': [{'finish_reason': 'stop', 'message': {
                            'role': 'assistant', 'content': 'Review complete.'}}]}
                    adapter = OpenAIChatTools(profile, None)
                audit = Mock()
                loop = AgentLoop(
                    task=task, profile=profile, executor=None, adapter=adapter, audit=audit,
                    screener=Screener(['blue meadow']), history=new_history(task),
                    clock=lambda: 0.0, persist=lambda _history: None)
                result = loop.run()
                self.assertEqual(result.code, 'TURN_BUDGET_EXCEEDED')
                self.assertEqual(result.served_model, expected)
                audit.append.assert_called_once()
                record = audit.append.call_args
                self.assertEqual(record.args, ('model_call',))
                self.assertEqual(record.kwargs['served_model'], expected)
                self.assertEqual(record.kwargs['redactions'], 0)

    def test_key_across_cut_is_refused_in_both_formats(self):
        # Labelled synthetic stand-ins; the real check never sees a real key.
        key = 'plain phrase' * 25
        name = 'of words ' * 19 + key
        self.assertIn(key, name)
        self.assertNotIn(key, name[:200])
        self.assertIn(key[:12], name[:200])
        for adapter in (adapter_anthropic, adapter_gemini):
            with self.subTest(adapter=adapter.name):
                reply = (adapter_anthropic._reply if adapter is adapter_anthropic
                         else adapter_gemini._reply)
                with self.assertRaises(ModelError) as caught:
                    if adapter is adapter_anthropic:
                        reply({'model': name, 'stop_reason': 'end_turn',
                               'content': [{'type': 'text', 'text': 'Done.'}]}, key)
                    else:
                        reply({'modelVersion': name,
                               'candidates': [{'finishReason': 'STOP',
                                               'content': {'role': 'model',
                                                           'parts': [{'text': 'Done.'}]}}]}, key)
                self.assertEqual(caught.exception.code, 'MALFORMED_RESPONSE')

    def test_long_name_without_key_kept_under_two_hundred(self):
        name = 'a' * 300
        for adapter in (adapter_anthropic, adapter_gemini):
            with self.subTest(adapter=adapter.name):
                reply = (adapter_anthropic._reply if adapter is adapter_anthropic
                         else adapter_gemini._reply)
                if adapter is adapter_anthropic:
                    result = reply({'model': name, 'stop_reason': 'end_turn',
                                    'content': [{'type': 'text', 'text': 'Done.'}]}, None)
                else:
                    result = reply({'modelVersion': name,
                                    'candidates': [{'finishReason': 'STOP',
                                                    'content': {'role': 'model',
                                                                'parts': [{'text': 'Done.'}]}}]}, None)
                self.assertEqual(len(result.served_model), 200)
