"""业务对话流：Ollama NDJSON / OpenAI 兼容 SSE；不自动重试生成。"""
import asyncio
import json
from time import monotonic

import httpx

from app.core.config import get_settings
from app.core.model_urls import normalize_model_base_url
from app.integrations.model_stream import (
    StreamRedactor,
    bounded_lines,
    make_async_client,
)
from app.integrations.models import (
    ModelCallError,
    check_status,
    invalid_response,
    ollama_diagnostics,
    response_limit_error,
)

MAX_CONTENT_CHARACTERS = 120000


# 把 Ollama NDJSON 或兼容 API 的多行 SSE 解析为数据包，保留完成标记语义。
async def packets(response, ollama, *, counters=None):
    counters = counters if counters is not None else {}
    pending, event_bytes = [], 0
    limit = get_settings().model_stream_max_event_bytes
    async for line in bounded_lines(response, counters=counters):
        if line.strip():
            event_bytes += len(line.encode('utf-8')) + 1
            counters['event_bytes'] = max(counters.get('event_bytes', 0), event_bytes)
            if event_bytes > limit:
                raise response_limit_error('event_bytes', limit, counters)
        if ollama:
            if line.strip():
                counters['received_packets'] = counters.get('received_packets', 0) + 1
                yield json.loads(line)
            event_bytes = 0
        elif not line.strip():
            if pending:
                raw = '\n'.join(pending).strip()
                pending = []
                counters['received_packets'] = counters.get('received_packets', 0) + 1
                yield None if raw == '[DONE]' else json.loads(raw)
            event_bytes = 0
        elif line.startswith('data:'):
            pending.append(line[5:].lstrip())
    if pending:
        raw = '\n'.join(pending).strip()
        counters['received_packets'] = counters.get('received_packets', 0) + 1
        yield None if raw == '[DONE]' else json.loads(raw)


# 在有界错误正文内识别明确的结构化参数不支持，避免对普通故障盲目降级。
async def rejection_message(response):
    """识别服务端对指定参数的明确拒绝，避免将上游错误正文暴露给调用方。"""
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data.extend(chunk[:8192 - len(data)])
        if len(data) >= 8192:
            break
    try:
        error = json.loads(data).get('error', {})
        message = str(error.get('message', '')).lower() if isinstance(error, dict) else str(error).lower()
        return message
    except (ValueError, AttributeError):
        return ''


# 同时匹配参数名与拒绝类措辞，只在上游明确不支持参数时进入兼容处理。
def unsupported_parameter(message, names):
    return any(name in message for name in names) and any(
        word in message for word in ('not support', 'unsupported', 'unknown', 'unrecognized', '不支持'))


def ollama_format(schema):
    """避免 Ollama 为长文本上限生成不可解析的重复规则。完整契约仍由 Harness 校验。"""
    if isinstance(schema, list):
        return [ollama_format(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    # 0.34 的 sampler 会拒绝正文章节、审校意见中的 2000 字符规则。
    # 保留短字段和数组等结构限制，正文的长字符串上限由提示词和写入前的校验处理。
    result = schema.copy()
    for key in ('$defs', 'definitions', 'properties', 'patternProperties', 'dependentSchemas'):
        if key in schema:
            result[key] = {name: ollama_format(child) for name, child in schema[key].items()}
    for key in ('items', 'prefixItems', 'allOf', 'anyOf', 'oneOf', 'not', 'additionalProperties',
                'propertyNames', 'contains', 'if', 'then', 'else', 'unevaluatedItems', 'unevaluatedProperties'):
        if key in schema:
            result[key] = ollama_format(schema[key])
    if schema.get('type') == 'string' and schema.get('maxLength', 0) > 1024:
        result.pop('maxLength')
    return result


# 使用保存的生成参数调用真实流接口，转换增量、完成和诊断事件。
# 共享总预算约束整个请求；脱敏跨分片秘密，取消或退出迭代时关闭上游连接，不自动重试生成。
async def stream_chat(connection, messages, *, budget=None, output_schema=None):
    settings = get_settings()
    budget, started = settings.chat_request_timeout_seconds if budget is None else budget, monotonic()
    ollama = connection.provider == 'ollama'
    base = normalize_model_base_url(connection.base_url, connection.provider)
    headers = {'Authorization': f'Bearer {connection.api_key}'} if connection.api_key else {}
    payload = {'model': connection.model_name, 'messages': messages, 'stream': True}
    if ollama:
        payload.update(think=False, options={'num_ctx': connection.context_window_tokens,
            'num_predict': connection.max_tokens, 'temperature': connection.temperature})
        if output_schema is not None:
            payload['format'] = ollama_format(output_schema)
    else:
        payload.update(temperature=connection.temperature, max_tokens=connection.max_tokens, stream_options={'include_usage': True})
        if output_schema is not None:
            payload['response_format'] = {'type': 'json_object'}
    endpoint = '/api/chat' if ollama else '/chat/completions'
    redactor = StreamRedactor(connection.api_key)
    content, first_ms, completed, diagnostics, finish_reason = '', None, False, {}, None
    counters = {'received_bytes': 0, 'content_characters': 0, 'reasoning_characters': 0, 'received_packets': 0,
                'max_output_tokens': connection.max_tokens}
    try:
        async with asyncio.timeout(budget), make_async_client() as client:
            yield {'type': 'status', 'phase': 'waiting', 'message': '等待模型首段输出'}
            for usage_attempt in range(2):
                async with client.stream('POST', base + endpoint, json=payload, headers=headers,
                        timeout=httpx.Timeout(budget, connect=settings.model_connect_timeout_seconds)) as response:
                    if response.status_code in (400, 422):
                        message = await rejection_message(response)
                        if not ollama and usage_attempt == 0 and unsupported_parameter(message, ('stream_options', 'include_usage')):
                            payload.pop('stream_options', None)
                            continue
                        if output_schema is not None and (
                            unsupported_parameter(message, ('response_format', 'json_object', 'format', 'structured'))
                            or (ollama and 'failed to parse grammar' in message)
                        ):
                            raise ModelCallError('MODEL_STRUCTURED_OUTPUT_UNSUPPORTED', '模型服务不支持结构化输出参数')
                    check_status(response.status_code)
                    async for packet in packets(response, ollama, counters=counters):
                        if packet is None and not ollama:
                            completed = True
                            break
                        if not isinstance(packet, dict) or packet.get('error'):
                            invalid_response()
                        if ollama:
                            message = packet.get('message', {})
                            if not isinstance(message, dict) or type(packet.get('done', False)) is not bool:
                                invalid_response()
                            text = message.get('content', '')
                            completed = packet.get('done', False)
                            if completed:
                                diagnostics = ollama_diagnostics(packet, connection.context_window_tokens)
                                finish_reason = packet.get('done_reason')
                        else:
                            usage = packet.get('usage')
                            if isinstance(usage, dict):
                                inp, out = usage.get('prompt_tokens'), usage.get('completion_tokens')
                                if all(type(v) is int and 0 <= v <= 1_000_000_000 for v in (inp, out)):
                                    diagnostics.update(input_tokens=inp, output_tokens=out)
                            choices = packet.get('choices', [])
                            if not isinstance(choices, list):
                                invalid_response()
                            if not choices:
                                continue
                            choice = choices[0]
                            delta = choice.get('delta', {})
                            text = delta.get('content') or ''
                            reasoning = delta.get('reasoning_content')
                            if isinstance(reasoning, str):
                                counters['reasoning_characters'] += len(reasoning)
                            finish_reason = choice.get('finish_reason') or finish_reason
                        if not isinstance(text, str):
                            invalid_response()
                        if text:
                            if first_ms is None:
                                first_ms = round((monotonic() - started) * 1000)
                            safe = redactor.feed(text)
                            counters['content_characters'] = len(content) + len(safe)
                            if counters['content_characters'] > MAX_CONTENT_CHARACTERS:
                                raise response_limit_error('content_characters', MAX_CONTENT_CHARACTERS, counters)
                            if safe:
                                content += safe
                                yield {'type': 'delta', 'text': safe, 'first_content_ms': first_ms}
                        if completed:
                            break
                break
            tail = redactor.feed('', final=True)
            counters['content_characters'] = len(content) + len(tail)
            if counters['content_characters'] > MAX_CONTENT_CHARACTERS:
                raise response_limit_error('content_characters', MAX_CONTENT_CHARACTERS, counters)
            if tail:
                content += tail
                yield {'type': 'delta', 'text': tail, 'first_content_ms': first_ms}
            if not completed:
                raise ModelCallError('MODEL_STREAM_INCOMPLETE', '回答在完成前中断，可重新生成')
            if not content.strip():
                invalid_response()
            yield {'type': 'result', 'latency_ms': round((monotonic() - started) * 1000),
                'first_content_ms': first_ms, 'diagnostics': {**diagnostics, 'stream': counters},
                'finish_reason': finish_reason if finish_reason in ('stop', 'length', 'limit') else None}
    except httpx.ConnectTimeout:
        raise ModelCallError('MODEL_CONNECT_TIMEOUT', '无法及时连接模型服务，请检查服务地址与网络', 504) from None
    except (httpx.TimeoutException, TimeoutError):
        stage = '回答尚未完成' if first_ms is not None else '尚未收到首段输出'
        raise ModelCallError('MODEL_TIMEOUT', f'等待模型超过 {budget:g} 秒，{stage}。服务可能繁忙，可稍后重新生成。', 504) from None
    except httpx.RequestError:
        raise ModelCallError('MODEL_CONNECTION_FAILED', '模型连接中断，可稍后重新生成') from None
    except (ValueError, UnicodeError, TypeError, KeyError, IndexError, AttributeError):
        invalid_response()
