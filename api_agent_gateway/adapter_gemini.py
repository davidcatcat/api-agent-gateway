"""Translate gateway history to and from non-streaming Gemini generateContent."""
from __future__ import annotations

import json
from typing import Optional

from .adapter_anthropic import _check_strings
from .adapters import MAX_TOOL_CALLS, ModelError, ModelReply, _JsonTransport
from .contract import Profile

_FILTERED = frozenset(('SAFETY', 'RECITATION', 'BLOCKLIST', 'PROHIBITED_CONTENT', 'SPII',
                       'IMAGE_SAFETY', 'IMAGE_PROHIBITED_CONTENT', 'IMAGE_RECITATION'))
_SIGNATURE = 'skip_thought_signature_validator'


def _contents(history: list[dict]) -> list[dict]:
    turns = []
    pending = {}
    for message in history:
        role = 'model' if message['role'] == 'assistant' else 'user'
        parts = []
        content = message.get('content')
        if message['role'] == 'tool':
            ref = pending.pop(message['tool_call_id'])
            # Screening a tool result can make its serialized JSON invalid.
            try:
                result = json.loads(content)
            except ValueError:
                result = content
            if not isinstance(result, dict):
                result = {'output': result}
            parts.append({'functionResponse': {**ref, 'response': result}})
        elif content and content.strip():
            parts.append({'text': content})
        for index, call in enumerate(message.get('tool_calls') or []):
            fn = call['function']
            ref = {'name': fn['name']}
            # History IDs distinguish supplied IDs from turn-local placeholders.
            if call['id'].startswith('id:'):
                ref['id'] = call['id'][3:]
            pending[call['id']] = ref
            part = {'functionCall': {**ref, 'args': json.loads(fn['arguments'])}}
            if index == 0:
                part['thoughtSignature'] = _SIGNATURE
            parts.append(part)
        if not parts:
            continue
        if turns and turns[-1]['role'] == role:
            turns[-1]['parts'].extend(parts)
        else:
            turns.append({'role': role, 'parts': parts})
    return turns


def _usage(raw: object) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    if 'candidatesTokenCount' not in raw and 'thoughtsTokenCount' not in raw:
        return None
    counts = (raw.get('promptTokenCount'), raw.get('candidatesTokenCount', 0), raw.get('thoughtsTokenCount', 0))
    if any(type(n) is not int or n < 0 for n in counts):
        return None
    return {'input_tokens': counts[0], 'output_tokens': counts[1] + counts[2]}


def _reply(obj: dict, api_key: Optional[str]) -> ModelReply:
    served = obj.get('modelVersion')
    served = served[:200] if isinstance(served, str) and served else 'UNKNOWN'
    _check_strings(served, api_key)
    usage = _usage(obj.get('usageMetadata'))
    message = {'role': 'assistant', 'content': None}
    feedback = obj.get('promptFeedback', {})
    if not isinstance(feedback, dict):
        raise ModelError('MALFORMED_RESPONSE')
    block = feedback.get('blockReason')
    if isinstance(block, str) and block and block != 'BLOCK_REASON_UNSPECIFIED':
        return ModelReply(message, served, usage, 'content_filter')
    candidates = obj.get('candidates')
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        raise ModelError('MALFORMED_RESPONSE')
    candidate = candidates[0]
    stop = candidate.get('finishReason')
    if not isinstance(stop, str) or not stop:
        raise ModelError('MALFORMED_RESPONSE')
    if stop in _FILTERED:
        return ModelReply(message, served, usage, 'content_filter')
    if stop == 'MAX_TOKENS':
        # A truncated candidate can lack content or contain incomplete parts.
        content = candidate.get('content')
        parts = content.get('parts') if isinstance(content, dict) else None
        size = sum(len(p['text'].encode('utf-8', 'replace')) for p in parts
                   if isinstance(p, dict) and p.get('thought') is True
                   and isinstance(p.get('text'), str)) if isinstance(parts, list) else 0
        return ModelReply(message, served, usage, 'length', size)
    content = candidate.get('content', {})
    if not isinstance(content, dict) or content.get('role', 'model') != 'model':
        raise ModelError('MALFORMED_RESPONSE')
    parts = content.get('parts', [])
    if not isinstance(parts, list) or not parts:
        raise ModelError('MALFORMED_RESPONSE')
    texts, calls = [], []
    ids = set()
    for part in parts:
        if not isinstance(part, dict) or type(part.get('thought', False)) is not bool:
            raise ModelError('MALFORMED_RESPONSE')
        if part.get('thought'):
            continue
        if 'text' in part and 'functionCall' not in part:
            if not isinstance(part['text'], str):
                raise ModelError('MALFORMED_RESPONSE')
            texts.append(part['text'])
            continue
        call = part.get('functionCall')
        if not isinstance(call, dict) or 'text' in part or stop != 'STOP' or len(calls) >= MAX_TOOL_CALLS * 4:
            raise ModelError('MALFORMED_RESPONSE')
        name, args = call.get('name'), call.get('args', {})
        if not isinstance(name, str) or not name or len(name) > 128 or not isinstance(args, dict):
            raise ModelError('MALFORMED_RESPONSE')
        cid = f'local:{len(calls)}'
        if 'id' in call:
            supplied = call['id']
            if not isinstance(supplied, str) or not supplied or len(supplied) > 256 or supplied in ids:
                raise ModelError('MALFORMED_RESPONSE')
            ids.add(supplied)
            cid = 'id:' + supplied
        _check_strings([cid, name, args], api_key)
        arguments = json.dumps(args, ensure_ascii=False, allow_nan=False)
        calls.append({'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': arguments}})
    message['content'] = ''.join(texts) or None
    _check_strings(message['content'], api_key)
    if calls:
        message['tool_calls'] = calls
    reason = 'tool_calls' if calls else 'stop' if stop == 'STOP' else 'other'
    return ModelReply(message, served, usage, reason)


class GeminiGenerateContent:
    name = 'gemini-generate-content'

    def __init__(self, profile: Profile, api_key: Optional[str]):
        self.profile = profile
        self._api_key = api_key
        headers = {'x-goog-api-key': api_key} if api_key else {}
        url = f'{profile.base_url}/models/{profile.model}:generateContent'
        self._transport = _JsonTransport(url, headers)

    def build_request(self, messages: list[dict], tools: list[dict], max_tokens: int) -> dict:
        declarations = []
        for tool in tools:
            fn = tool['function']
            declarations.append({'name': fn['name'], 'description': fn['description'],
                                 'parametersJsonSchema': fn['parameters']})
        mode = 'ANY' if self.profile.tool_choice == 'required' else 'AUTO'
        extra = self.profile.request_extra.copy()
        config = extra.pop('generation_config', extra.get('generationConfig', {}))
        return {**extra, 'systemInstruction': {'parts': [{'text': messages[0]['content']}]},
                'contents': _contents(messages[1:]), 'tools': [{'functionDeclarations': declarations}],
                'toolConfig': {'functionCallingConfig': {'mode': mode}},
                'generationConfig': {**config, 'maxOutputTokens': max_tokens}}

    def call(self, body_bytes: bytes, timeout: float) -> ModelReply:
        try:
            return _reply(self._transport.post(body_bytes, timeout), self._api_key)
        except (ValueError, RecursionError):
            raise ModelError('MALFORMED_RESPONSE') from None
