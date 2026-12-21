"""Single-request native chat protocol over the existing private model transport.

Calls are unexecuted protocol suggestions. Business validation and authorization
remain with the existing Agent owner; provider IDs never grant permission.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import http.client
import json
import math
import re
from types import MappingProxyType
from typing import Literal
import unicodedata
import urllib.error

from .gateway import (
    HTTPModelClient, MAX_RESPONSE_BYTES, MAX_STREAM_LINE_BYTES, _HTTPModelStream,
    _ThinkTagSplitter, _model_text, _visible_content,
)

MAX_CHAT_REQUEST_BYTES = 256 * 1024
MAX_CHAT_ARGUMENT_BYTES = 16 * 1024
MAX_CHAT_DEPTH = 16
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}\Z')
_REQUEST_ERROR = 'model_chat_invalid_request'
_RESPONSE_ERROR = 'model_invalid_response'


def _value(value, depth=0):
    """Copy only finite, UTF-8 JSON values, bounding cycles by nesting depth."""
    if isinstance(value, Mapping):
        if depth >= MAX_CHAT_DEPTH:
            raise ValueError
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError
            key.encode('utf-8')
            result[key] = _value(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        if depth >= MAX_CHAT_DEPTH:
            raise ValueError
        return [_value(item, depth + 1) for item in value]
    if isinstance(value, str):
        value.encode('utf-8')
        return value
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ValueError


def _bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':'), sort_keys=True).encode('utf-8')


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _name(value):
    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        raise ValueError
    return value


def _call_id(value):
    if (not isinstance(value, str) or not value
            or len(value.encode('utf-8')) > 128
            or any(unicodedata.category(char) == 'Cc' for char in value)):
        raise ValueError
    return value


def _schema(value):
    if isinstance(value, dict):
        if '$ref' in value:
            raise ValueError
        for item in value.values():
            _schema(item)
    elif isinstance(value, list):
        for item in value:
            _schema(item)


def _request_values(messages, tools, tool_choice, max_tokens):
    if (max_tokens is not None and (type(max_tokens) is not int or max_tokens <= 0)
            or not isinstance(tool_choice, str) or tool_choice not in {'none', 'auto'}
            or not isinstance(messages, (list, tuple)) or not 1 <= len(messages) <= 64
            or not isinstance(tools, (list, tuple)) or len(tools) > 8):
        raise ValueError
    messages, tools = _value(messages), _value(tools)
    names = set()
    for tool in tools:
        if (not isinstance(tool, dict) or set(tool) != {'name', 'description', 'parameters'}
                or not isinstance(tool['description'], str)
                or len(tool['description'].encode('utf-8')) > 4096):
            raise ValueError
        name = _name(tool['name'])
        if name in names:
            raise ValueError
        names.add(name)
        parameters = tool['parameters']
        if (not isinstance(parameters, dict) or parameters.get('type') != 'object'
                or not isinstance(parameters.get('properties'), dict)
                or 'additionalProperties' in parameters
                and type(parameters['additionalProperties']) is not bool):
            raise ValueError
        required = parameters.get('required', [])
        if (not isinstance(required, list) or any(not isinstance(key, str) for key in required)
                or len(set(required)) != len(required)
                or any(key not in parameters['properties'] for key in required)):
            raise ValueError
        _schema(parameters)
    if tool_choice == 'auto' and not tools:
        raise ValueError
    pending = None
    used_ids = set()
    has_user = False
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or not isinstance(message.get('content'), str):
            raise ValueError
        role = message.get('role')
        if pending is not None and role != 'tool':
            raise ValueError
        if role in ('system', 'user'):
            if (set(message) != {'role', 'content'} or not message['content'].strip()
                    or role == 'system' and index != 0):
                raise ValueError
            has_user = has_user or role == 'user'
        elif role == 'assistant':
            if set(message) - {'role', 'content', 'tool_calls'}:
                raise ValueError
            calls = message.get('tool_calls', [])
            if not isinstance(calls, list) or len(calls) > 1:
                raise ValueError
            if not calls and not message['content'].strip():
                raise ValueError
            if calls:
                call = calls[0]
                if (not isinstance(call, dict)
                        or set(call) != {'index', 'provider_call_id', 'name', 'arguments'}
                        or type(call['index']) is not int or call['index'] != 0
                        or not isinstance(call['arguments'], dict)
                        or len(_bytes(call['arguments'])) > MAX_CHAT_ARGUMENT_BYTES):
                    raise ValueError
                _name(call['name'])
                pending = _call_id(call['provider_call_id'])
                if pending in used_ids:
                    raise ValueError
                used_ids.add(pending)
        elif role == 'tool':
            if (set(message) != {'role', 'content', 'tool_call_id'} or pending is None
                    or message['tool_call_id'] != pending):
                raise ValueError
            pending = None
        else:
            raise ValueError
    if pending is not None or not has_user:
        raise ValueError
    return _freeze(messages), _freeze(tools)


@dataclass(frozen=True, kw_only=True, init=False)
class ChatRequest:
    messages: tuple
    tools: tuple = ()
    tool_choice: str = 'none'
    max_tokens: int | None = None
    enable_thinking: bool = False

    def __init__(self, *, messages, tools=(), tool_choice='none', max_tokens=None,
                 enable_thinking=False, **unsupported):
        if unsupported or type(enable_thinking) is not bool:
            raise ValueError(_REQUEST_ERROR)
        object.__setattr__(self, 'messages', messages)
        object.__setattr__(self, 'tools', tools)
        object.__setattr__(self, 'tool_choice', tool_choice)
        object.__setattr__(self, 'max_tokens', max_tokens)
        object.__setattr__(self, 'enable_thinking', enable_thinking)
        self.__post_init__()

    def __post_init__(self):
        try:
            messages, tools = _request_values(
                self.messages, self.tools, self.tool_choice, self.max_tokens)
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise ValueError(_REQUEST_ERROR) from None
        object.__setattr__(self, 'messages', messages)
        object.__setattr__(self, 'tools', tools)


@dataclass(frozen=True)
class ChatResult:
    text: str
    tool_calls: tuple
    finish_reason: str
    provider_finish_reason: str | None
    usage: Mapping


@dataclass(frozen=True)
class ChatEvent:
    kind: Literal['reasoning_delta', 'text_delta', 'completed']
    text: str = ''
    result: ChatResult | None = None


def _payload(client, request, stream):
    if not isinstance(client, HTTPModelClient) or not isinstance(request, ChatRequest):
        raise ValueError(_REQUEST_ERROR)
    try:
        messages = _value(request.messages)
        previous_name = None
        for message in messages:
            if message.get('tool_calls'):
                call = message['tool_calls'][0]
                previous_name = call['name']
                function = {'name': call['name'], 'arguments': call['arguments']}
                if client.provider == 'vllm':
                    function['arguments'] = _bytes(function['arguments']).decode('utf-8')
                message['tool_calls'] = [{'id': call['provider_call_id'],
                                          'type': 'function', 'function': function}]
                if client.provider == 'ollama':
                    message['tool_calls'][0].pop('type')
            elif message['role'] == 'tool' and client.provider == 'ollama':
                message['tool_name'] = previous_name
        payload = {'model': client.model, 'messages': messages, 'stream': stream}
        if request.tool_choice == 'auto':
            payload['tools'] = [{'type': 'function', 'function': tool}
                                for tool in _value(request.tools)]
        if client.provider == 'vllm':
            payload.update(tool_choice=request.tool_choice,
                           chat_template_kwargs={'enable_thinking': request.enable_thinking})
            if request.max_tokens is not None:
                payload['max_tokens'] = request.max_tokens
            if stream:
                payload['stream_options'] = {'include_usage': True}
        else:
            payload['think'] = request.enable_thinking
            if request.max_tokens is not None:
                payload['options'] = {'num_predict': request.max_tokens}
        payload = _value(payload)
        # _request uses the original encoder; measure those exact bytes, including
        # its separators, rather than a smaller compact representation.
        if len(json.dumps(payload, ensure_ascii=False).encode('utf-8')) > MAX_CHAT_REQUEST_BYTES:
            raise ValueError
        return payload
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError(_REQUEST_ERROR) from None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _constant(_value):
    raise ValueError


def _loads(raw):
    try:
        if isinstance(raw, bytes):
            raw = raw.decode('utf-8')
        value = json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)
        value = _value(value)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise RuntimeError(_RESPONSE_ERROR) from None


def _arguments(value):
    try:
        if not isinstance(value, Mapping):
            raise ValueError
        value = _value(value)
        size = len(_bytes(value))
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise RuntimeError(_RESPONSE_ERROR) from None
    if size > MAX_CHAT_ARGUMENT_BYTES:
        raise RuntimeError('model_response_too_large')
    return value


def _call(request, name, arguments, provider_call_id, *, require_id):
    try:
        _name(name)
        if provider_call_id is not None or require_id:
            _call_id(provider_call_id)
        if request.tool_choice != 'auto' or name not in {tool['name'] for tool in request.tools}:
            raise ValueError
    except (ValueError, TypeError):
        raise RuntimeError(_RESPONSE_ERROR) from None
    return {'index': 0, 'provider_call_id': provider_call_id,
            'name': name, 'arguments': _arguments(arguments)}


def _usage(body, provider, usage):
    if provider == 'vllm':
        native = body.get('usage')
        if native is None:
            return
        if not isinstance(native, dict):
            raise RuntimeError(_RESPONSE_ERROR)
        fields = {'input_tokens': 'prompt_tokens', 'output_tokens': 'completion_tokens',
                  'total_tokens': 'total_tokens'}
    else:
        native = body
        fields = {'input_tokens': 'prompt_eval_count', 'output_tokens': 'eval_count'}
    for target, source in fields.items():
        value = native.get(source)
        if value is not None:
            if (type(value) is not int or value < 0
                    or usage[target] is not None and usage[target] != value):
                raise RuntimeError(_RESPONSE_ERROR)
            usage[target] = value


def _empty_usage():
    return {'input_tokens': None, 'output_tokens': None, 'total_tokens': None}


def _result(text, call, reason, usage):
    return ChatResult(text=text, tool_calls=_freeze([call] if call else []),
                      finish_reason='tool_calls' if call else 'stop',
                      provider_finish_reason=reason, usage=_freeze(dict(usage)))


def _vllm_choice(body):
    choices = body.get('choices')
    if (not isinstance(choices, list) or len(choices) != 1
            or not isinstance(choices[0], dict)
            or type(choices[0].get('index')) is not int or choices[0]['index'] != 0):
        raise RuntimeError(_RESPONSE_ERROR)
    return choices[0]


def _index(value):
    if type(value) is not int or value != 0:
        raise RuntimeError(_RESPONSE_ERROR)


def _text(message, has_call, *, delta=False):
    text = message.get('content')
    if text is None and (has_call or delta):
        return ''
    if not isinstance(text, str):
        raise RuntimeError(_RESPONSE_ERROR)
    return text


def _completed_text(message, has_call, request):
    value = _text(message, has_call)
    return _visible_content(value) if request.enable_thinking else value


def _vllm_complete(body, request):
    if 'error' in body:
        raise RuntimeError(_RESPONSE_ERROR)
    choice = _vllm_choice(body)
    message = choice.get('message')
    if not isinstance(message, dict) or message.get('role') != 'assistant':
        raise RuntimeError(_RESPONSE_ERROR)
    calls = message.get('tool_calls', [])
    if not isinstance(calls, list) or len(calls) > 1:
        raise RuntimeError(_RESPONSE_ERROR)
    call = None
    if calls:
        native = calls[0]
        if not isinstance(native, dict) or native.get('type') != 'function':
            raise RuntimeError(_RESPONSE_ERROR)
        if 'index' in native:
            _index(native['index'])
        function = native.get('function')
        if not isinstance(function, dict) or not isinstance(function.get('arguments'), str):
            raise RuntimeError(_RESPONSE_ERROR)
        call = _call(request, function.get('name'), _loads(function['arguments']),
                     native.get('id'), require_id=True)
    reason = choice.get('finish_reason')
    if reason != ('tool_calls' if call else 'stop'):
        raise RuntimeError(_RESPONSE_ERROR)
    usage = _empty_usage()
    _usage(body, 'vllm', usage)
    return _result(_completed_text(message, bool(call), request), call, reason, usage)


def _ollama_call(message, request, previous):
    calls = message.get('tool_calls', [])
    if not isinstance(calls, list) or len(calls) > 1:
        raise RuntimeError(_RESPONSE_ERROR)
    if not calls:
        return previous
    native = calls[0]
    function = native.get('function') if isinstance(native, dict) else None
    if not isinstance(function, dict):
        raise RuntimeError(_RESPONSE_ERROR)
    _index(function.get('index', 0))
    if 'index' in native:
        _index(native['index'])
    call = _call(request, function.get('name'), function.get('arguments'),
                 native.get('id'), require_id=False)
    if previous is not None:
        if (previous['name'] != call['name']
                or _bytes(previous['arguments']) != _bytes(call['arguments'])
                or previous['provider_call_id'] is not None
                and call['provider_call_id'] is not None
                and previous['provider_call_id'] != call['provider_call_id']):
            raise RuntimeError(_RESPONSE_ERROR)
        call['provider_call_id'] = previous['provider_call_id'] or call['provider_call_id']
    return call


def _ollama_message(body):
    if 'error' in body:
        raise RuntimeError(_RESPONSE_ERROR)
    if 'done' in body and type(body['done']) is not bool:
        raise RuntimeError(_RESPONSE_ERROR)
    message = body.get('message')
    if (not isinstance(message, dict) or message.get('role', 'assistant') != 'assistant'):
        raise RuntimeError(_RESPONSE_ERROR)
    return message


def _ollama_complete(body, request):
    message = _ollama_message(body)
    call = _ollama_call(message, request, None)
    if body.get('done') is not True:
        raise RuntimeError('model_incomplete_response')
    if body.get('done_reason') != 'stop':
        raise RuntimeError(_RESPONSE_ERROR)
    usage = _empty_usage()
    _usage(body, 'ollama', usage)
    return _result(_completed_text(message, bool(call), request), call, body['done_reason'], usage)


def chat_generate(client, request):
    payload = _payload(client, request, False)
    from operations.resource_pressure import require_resource_capacity
    require_resource_capacity('generate')
    body = _loads(client._read_generation(payload, max_tokens=request.max_tokens, chat=True))
    if client.provider == 'vllm':
        return _vllm_complete(body, request)
    return _ollama_complete(body, request)


def _lines(response, request):
    received = 0
    line_size = -1 if request.max_tokens is None else MAX_STREAM_LINE_BYTES + 1
    while True:
        raw = response.readline(line_size)
        if not raw:
            return
        if request.max_tokens is not None:
            received += len(raw)
            if len(raw) > MAX_STREAM_LINE_BYTES or received > MAX_RESPONSE_BYTES:
                raise RuntimeError('model_response_too_large')
        try:
            yield raw.decode('utf-8').rstrip('\r\n')
        except UnicodeDecodeError:
            raise RuntimeError(_RESPONSE_ERROR) from None


def _sse(response, request):
    data = []
    frame_bytes = 0
    for line in _lines(response, request):
        if not line:
            if data:
                yield '\n'.join(data)
                data = []
                frame_bytes = 0
            continue
        if line.startswith(':'):
            continue
        field, separator, value = line.partition(':')
        if field == 'data':
            if request.max_tokens is not None:
                frame_bytes += len(value.encode('utf-8')) + 1
                if frame_bytes > MAX_STREAM_LINE_BYTES:
                    raise RuntimeError('model_response_too_large')
            data.append(value[1:] if value.startswith(' ') else value)


def _delta_call(delta, accumulated):
    calls = delta.get('tool_calls', [])
    if not isinstance(calls, list) or len(calls) > 1:
        raise RuntimeError(_RESPONSE_ERROR)
    if not calls:
        return
    native = calls[0]
    if not isinstance(native, dict):
        raise RuntimeError(_RESPONSE_ERROR)
    _index(native.get('index'))
    accumulated['present'] = True
    for field in ('id', 'type'):
        if field in native:
            value = native[field]
            if (not isinstance(value, str) or not value
                    or field in accumulated and accumulated[field] != value):
                raise RuntimeError(_RESPONSE_ERROR)
            accumulated[field] = value
    if 'function' in native:
        function = native['function']
        if not isinstance(function, dict):
            raise RuntimeError(_RESPONSE_ERROR)
        if 'name' in function:
            name = function['name']
            if (not isinstance(name, str) or not name
                    or 'name' in accumulated and accumulated['name'] != name):
                raise RuntimeError(_RESPONSE_ERROR)
            accumulated['name'] = name
        if 'arguments' in function:
            arguments = function['arguments']
            if not isinstance(arguments, str):
                raise RuntimeError(_RESPONSE_ERROR)
            accumulated['arguments'].append(arguments)


def _chat_delta(text, kind, value):
    if kind == 'reasoning':
        return ChatEvent('reasoning_delta', value)
    text.append(value)
    return ChatEvent('text_delta', value)


def _chat_deltas(text, content, splitter, *reasoning_values):
    if splitter:
        reasoning = _model_text(*reasoning_values)
        if reasoning:
            yield ChatEvent('reasoning_delta', reasoning)
        for part in splitter.feed(content):
            yield _chat_delta(text, part.kind, part.text)
    elif content:
        yield _chat_delta(text, 'content', content)


def _vllm_parts(response, request):
    text = []
    splitter = _ThinkTagSplitter() if request.enable_thinking else None
    accumulated = {'arguments': []}
    usage = _empty_usage()
    reason = None
    call = None
    for frame in _sse(response, request):
        if frame == '[DONE]':
            if reason is None:
                raise RuntimeError(_RESPONSE_ERROR)
            if splitter:
                for part in splitter.finish():
                    yield _chat_delta(text, part.kind, part.text)
            return _result(''.join(text), call, reason, usage)
        body = _loads(frame)
        if 'error' in body:
            raise RuntimeError(_RESPONSE_ERROR)
        _usage(body, 'vllm', usage)
        if reason is not None:
            if body.get('choices') != [] or not isinstance(body.get('usage'), dict):
                raise RuntimeError(_RESPONSE_ERROR)
            continue
        choice = _vllm_choice(body)
        delta = choice.get('delta')
        if (not isinstance(delta, dict) or 'role' in delta and delta['role'] != 'assistant'):
            raise RuntimeError(_RESPONSE_ERROR)
        _delta_call(delta, accumulated)
        content = _text(delta, False, delta=True)
        yield from _chat_deltas(text, content, splitter, delta.get('reasoning_content'),
                                delta.get('reasoning'))
        finish = choice.get('finish_reason')
        if finish is not None:
            if accumulated.get('present'):
                if accumulated.get('type') != 'function':
                    raise RuntimeError(_RESPONSE_ERROR)
                call = _call(request, accumulated.get('name'),
                             _loads(''.join(accumulated['arguments'])),
                             accumulated.get('id'), require_id=True)
            if finish != ('tool_calls' if call else 'stop'):
                raise RuntimeError(_RESPONSE_ERROR)
            reason = finish
    raise RuntimeError('model_incomplete_response')


def _ollama_parts(response, request):
    text = []
    splitter = _ThinkTagSplitter() if request.enable_thinking else None
    call = None
    usage = _empty_usage()
    for line in _lines(response, request):
        if not line.strip():
            continue
        body = _loads(line)
        message = _ollama_message(body)
        call = _ollama_call(message, request, call)
        content = _text(message, bool(call), delta=request.enable_thinking)
        _usage(body, 'ollama', usage)
        yield from _chat_deltas(text, content, splitter, message.get('thinking'), body.get('thinking'))
        if body.get('done') is True:
            if body.get('done_reason') != 'stop':
                raise RuntimeError(_RESPONSE_ERROR)
            if splitter:
                for part in splitter.finish():
                    yield _chat_delta(text, part.kind, part.text)
            return _result(''.join(text), call, body['done_reason'], usage)
    raise RuntimeError('model_incomplete_response')


def _stream_parts(client, request, payload, transport):
    from operations.resource_pressure import require_resource_capacity
    require_resource_capacity('generate')
    response = None
    try:
        response = client._request(payload, stream=True, transport=transport, chat=True)
        parser = _vllm_parts if client.provider == 'vllm' else _ollama_parts
        result = yield from parser(response, request)
    except (http.client.HTTPException, urllib.error.URLError, OSError):
        raise RuntimeError('model_upstream_unavailable') from None
    finally:
        try:
            if response is not None:
                response.close()
        finally:
            transport.close()
    # Release raw I/O before the event is queued; ChatStream joins the reader
    # before handing this terminal result to its consumer.
    yield ChatEvent('completed', result=result)


class ChatStream:
    """Delegate all I/O, backpressure and cancellation to the existing reader."""

    def __init__(self, client, request):
        if not isinstance(request, ChatRequest):
            raise ValueError(_REQUEST_ERROR)
        snapshot = ChatRequest(messages=request.messages, tools=request.tools,
                               tool_choice=request.tool_choice, max_tokens=request.max_tokens,
                               enable_thinking=request.enable_thinking)
        payload = _payload(client, snapshot, True)
        self._stream = _HTTPModelStream(
            client, snapshot, parts_factory=lambda value, transport:
            _stream_parts(client, value, payload, transport))

    def poll(self, *, timeout):
        if self._stream.stopped.is_set():
            raise StopIteration
        event = self._stream.poll(timeout=timeout)
        if self._stream.stopped.is_set():
            raise StopIteration
        if event is not None and event.kind == 'completed':
            self._stream.close()
        return event

    def __iter__(self):
        return self

    def __next__(self):
        while True:
            event = self.poll(timeout=1)
            if event is not None:
                return event

    def close(self):
        self._stream.close()


def chat_stream(client, request):
    return ChatStream(client, request)
