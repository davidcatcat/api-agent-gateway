"""Translate between gateway history and the non-streaming Messages API."""
from __future__ import annotations

import json
from typing import Optional

from .adapters import MAX_TOOL_CALLS, ModelError, ModelReply, _JsonTransport
from .contract import Profile


def _messages(history: list[dict]) -> list[dict]:
    """Merge adjacent turns of the same role, keeping results before follow-up text."""
    turns = []
    for message in history:
        role = message['role']
        content = message.get('content')
        blocks = []
        if role == 'tool':
            role = 'user'
            blocks.append({'type': 'tool_result', 'tool_use_id': message['tool_call_id'],
                           'content': content})
        else:
            if content and content.strip():
                blocks.append({'type': 'text', 'text': content})
            for call in message.get('tool_calls') or []:
                fn = call['function']
                blocks.append({'type': 'tool_use', 'id': call['id'], 'name': fn['name'],
                               'input': json.loads(fn['arguments'])})
        if not blocks:
            continue
        if turns and turns[-1]['role'] == role:
            turns[-1]['content'].extend(blocks)
        else:
            turns.append({'role': role, 'content': blocks})
    return turns


def _usage(raw: object) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    counts = (raw.get('input_tokens'), raw.get('cache_read_input_tokens', 0),
              raw.get('cache_creation_input_tokens', 0), raw.get('output_tokens'))
    if any(type(n) is not int or n < 0 for n in counts):
        return None
    return {'input_tokens': sum(counts[:3]), 'output_tokens': counts[3]}


def _check_strings(value: object, api_key: Optional[str]) -> None:
    """Reject invalid Unicode and header echoes before escaping tool arguments."""
    if isinstance(value, str):
        value.encode('utf-8')
        if api_key and api_key in value:
            raise ModelError('MALFORMED_RESPONSE')
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_strings(key, api_key)
            _check_strings(item, api_key)
    elif isinstance(value, list):
        for item in value:
            _check_strings(item, api_key)


def _reply(obj: dict, api_key: Optional[str]) -> ModelReply:
    stop = obj.get('stop_reason')
    blocks = obj.get('content')
    if (not isinstance(stop, str) or not stop or not isinstance(blocks, list)
            or obj.get('role', 'assistant') != 'assistant' or obj.get('type', 'message') != 'message'):
        raise ModelError('MALFORMED_RESPONSE')
    reason = {'end_turn': 'stop', 'stop_sequence': 'stop', 'max_tokens': 'length',
              'refusal': 'content_filter', 'tool_use': 'tool_calls'}.get(stop, 'other')
    texts, calls = [], []
    ids = set()
    reasoning_bytes = 0
    for block in blocks:
        if not isinstance(block, dict):
            raise ModelError('MALFORMED_RESPONSE')
        kind = block.get('type')
        if kind == 'text':
            if not isinstance(block.get('text'), str):
                raise ModelError('MALFORMED_RESPONSE')
            texts.append(block['text'])
        elif kind in ('thinking', 'redacted_thinking'):
            value = block.get('thinking' if kind == 'thinking' else 'data')
            if isinstance(value, str):
                reasoning_bytes += len(value.encode('utf-8'))
        elif kind == 'tool_use':
            # A truncated answer may have incomplete arguments. Never replay them.
            if stop != 'tool_use':
                continue
            cid, name, args = block.get('id'), block.get('name'), block.get('input')
            if (not isinstance(cid, str) or not cid or len(cid) > 256 or cid in ids
                    or not isinstance(name, str) or not name or len(name) > 128
                    or not isinstance(args, dict)):
                raise ModelError('MALFORMED_RESPONSE')
            ids.add(cid)
            if len(calls) >= MAX_TOOL_CALLS * 4:
                raise ModelError('MALFORMED_RESPONSE')
            _check_strings([cid, name, args], api_key)
            arguments = json.dumps(args, ensure_ascii=False, allow_nan=False)
            calls.append({'id': cid, 'type': 'function',
                          'function': {'name': name, 'arguments': arguments}})
        else:
            raise ModelError('MALFORMED_RESPONSE')
    if stop == 'tool_use' and not calls:
        raise ModelError('MALFORMED_RESPONSE')
    message = {'role': 'assistant', 'content': ''.join(texts) or None}
    if calls:
        message['tool_calls'] = calls
    model = obj.get('model')
    served = model[:200] if isinstance(model, str) and model else 'UNKNOWN'
    _check_strings([served, message['content']], api_key)
    return ModelReply(message, served, _usage(obj.get('usage')), reason, reasoning_bytes)


class AnthropicMessages:
    name = 'anthropic-messages'

    def __init__(self, profile: Profile, api_key: Optional[str]):
        self.profile = profile
        self._api_key = api_key
        headers = {'anthropic-version': '2023-06-01'}
        if api_key:
            headers['x-api-key'] = api_key
        self._transport = _JsonTransport(profile.base_url + '/messages', headers)

    def build_request(self, messages: list[dict], tools: list[dict], max_tokens: int) -> dict:
        schemas = []
        for tool in tools:
            fn = tool['function']
            schemas.append({'name': fn['name'], 'description': fn['description'],
                            'input_schema': fn['parameters']})
        choice = 'any' if self.profile.tool_choice == 'required' else 'auto'
        # The gateway always places the system prompt first.
        return {**self.profile.request_extra, 'model': self.profile.model, 'system': messages[0]['content'],
                'messages': _messages(messages[1:]), 'tools': schemas, 'tool_choice': {'type': choice},
                'max_tokens': max_tokens, 'stream': False}

    def call(self, body_bytes: bytes, timeout: float) -> ModelReply:
        try:
            return _reply(self._transport.post(body_bytes, timeout), self._api_key)
        except (ValueError, RecursionError):
            raise ModelError('MALFORMED_RESPONSE') from None
