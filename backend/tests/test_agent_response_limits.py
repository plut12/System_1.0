"""模拟流式模型响应，验证传输大小限制、分阶段输出预算和中断后的诊断信息。"""
import asyncio
import json

import httpx
import pytest

from app.core.config import get_settings
from app.integrations import chat_stream
from app.integrations.models import ModelCallError, ModelConnection
from app.modules.academic import workflow
from app.modules.academic.contracts import EvidenceResult
from app.modules.agents.harness import structured_generate
from app.modules.agents.manuscript.output import decode
from app.services.agent_runs import response_diagnostics
from tests.test_chat_runs import mocked
from tests.test_model_stream import ByteStream


# 构造高输出上限的聊天连接，以便单独测试阶段预算。
def connection():
    return ModelConnection('api', 'chat', 'http://model.test/v1', 'writer', max_tokens=100000, api_key='fixture-secret')


# 从同步测试驱动异步聊天流，收集其完整事件序列。
def collect():
    # 异步遍历聊天流并按顺序保留每个事件。
    async def run():
        return [event async for event in chat_stream.stream_chat(connection(), [{'role': 'user', 'content': 'test'}])]
    return asyncio.run(run())


# 将增量和结束原因编码成单个服务端推送数据帧。
def packet(delta, finish=None):
    return ('data: ' + json.dumps({'choices': [{'delta': delta, 'finish_reason': finish}]}) + '\n\n').encode()


# 用指定字节片段构造流式响应，并接入模拟模型服务。
def serve(monkeypatch, chunks):
    upstream = ByteStream(chunks)
    mocked(monkeypatch, lambda _request: httpx.Response(200, stream=upstream))
    return upstream


# 验证推理流超过旧大小阈值时仍能返回较小的最终结构化结果。
def test_valid_reasoning_sse_over_old_two_megabytes_finishes_with_small_json(monkeypatch):
    reasoning = packet({'reasoning_content': 'x' * 256})
    count = (2 * 1024 * 1024) // len(reasoning) + 1
    upstream = serve(monkeypatch, [reasoning] * count + [packet({'content': '{"items":[]}'}, 'stop'), b'data: [DONE]\n\n'])
    events = collect()
    assert ''.join(event['text'] for event in events if event['type'] == 'delta') == '{"items":[]}'
    metrics = events[-1]['diagnostics']['stream']
    assert metrics['received_bytes'] > 2 * 1024 * 1024
    assert metrics['reasoning_characters'] == count * 256 and metrics['content_characters'] == 12
    assert 'fixture-secret' not in json.dumps(events) and 'x' * 100 not in json.dumps(events)
    assert upstream.closed


# 验证各大小限制分别生效，出错后关闭流且错误中不含原始数据。
@pytest.mark.parametrize('case,code,kind', [
    ('total', 'MODEL_STREAM_TOTAL_TOO_LARGE', 'transport_bytes'),
    ('line', 'MODEL_STREAM_LINE_TOO_LARGE', 'line_bytes'),
    ('event', 'MODEL_STREAM_EVENT_TOO_LARGE', 'event_bytes'),
    ('content', 'MODEL_CONTENT_TOO_LARGE', 'content_characters'),
])
def test_size_limits_are_distinct_and_close_stream_without_returning_raw_data(monkeypatch, case, code, kind):
    if case == 'total':
        monkeypatch.setattr(get_settings(), 'model_stream_max_bytes', 100)
        chunks = [b': heartbeat\n\n'] * 20
    elif case == 'line':
        monkeypatch.setattr(get_settings(), 'model_stream_max_line_bytes', 100)
        chunks = [b'data: ' + b'x' * 80, b'x' * 30]
    elif case == 'event':
        monkeypatch.setattr(get_settings(), 'model_stream_max_event_bytes', 100)
        chunks = [b'data: ' + b'x' * 30 + b'\n'] * 4
    else:
        monkeypatch.setattr(chat_stream, 'MAX_CONTENT_CHARACTERS', 100)
        chunks = [packet({'content': 'x' * 60}), packet({'content': 'x' * 60})]
    upstream = serve(monkeypatch, chunks)
    with pytest.raises(ModelCallError) as failure:
        collect()
    assert failure.value.code == code and failure.value.details['limit_kind'] == kind
    assert all(isinstance(value, int) for key, value in failure.value.details.items() if key != 'limit_kind')
    assert 'fixture-secret' not in json.dumps(failure.value.details) and 'x' * 30 not in json.dumps(failure.value.details)
    assert upstream.closed


# 验证包含多条短行的大网络分块按实际行长度校验。
def test_large_network_chunk_with_many_small_lines_is_not_a_large_single_line(monkeypatch):
    monkeypatch.setattr(get_settings(), 'model_stream_max_line_bytes', 200)
    raw = packet({'content': 'a'}) * 20 + b'data: [DONE]\n\n'
    assert len(raw) > 200
    serve(monkeypatch, [raw])
    events = collect()
    assert ''.join(event['text'] for event in events if event['type'] == 'delta') == 'a' * 20


# 验证跨分块的多字节字符按传输字节数计入行长度。
def test_multibyte_utf8_line_limit_counts_wire_bytes_across_chunks(monkeypatch):
    monkeypatch.setattr(get_settings(), 'model_stream_max_line_bytes', 100)
    raw = ('data: ' + '海' * 32).encode()
    serve(monkeypatch, [raw[:37], raw[37:]])
    with pytest.raises(ModelCallError) as failure:
        collect()
    assert failure.value.code == 'MODEL_STREAM_LINE_TOO_LARGE'
    assert failure.value.details['line_bytes'] == len(raw)


# 验证学术阶段限制全局模型输出上限，并保留冻结配置。
@pytest.mark.parametrize('role,maximum', [('academic-evidence', 8192), ('academic-planner', 4096),
    ('academic-synthesis', 4096), ('academic-reviewer', 8192), ('academic-writer', 16384)])
def test_academic_stage_budget_caps_global_model_without_mutating_snapshot(role, maximum):
    frozen = {'connection': connection()}
    bounded = workflow.node_connection(frozen, role)
    assert bounded.max_tokens == maximum and frozen['connection'].max_tokens == 100000
    assert bounded.api_key == frozen['connection'].api_key


# 验证阶段预算同时遵守较低的用户限制和证据阶段上限。
def test_stage_budget_honors_lower_user_limit_and_configured_evidence_ceiling(monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(get_settings(), 'academic_evidence_max_output_tokens', 4096)
    assert workflow.node_connection({'connection': connection()}, 'academic-evidence').max_tokens == 4096
    assert workflow.node_connection({'connection': replace(connection(), max_tokens=1024)}, 'academic-evidence').max_tokens == 1024


# 验证全局输出配置超过上下文时，证据仍按阶段预算裁剪。
def test_fitting_evidence_uses_stage_budget_even_when_global_output_exceeds_context(monkeypatch):
    monkeypatch.setattr(workflow, 'activate', lambda *_: {'display_name': 'evidence', 'instructions': '', 'guidance': ''})
    frozen = {'connection': connection(), 'definition': {}, 'window': 32768}
    payload = workflow.fit_items(frozen, 'academic-evidence', EvidenceResult, {'source': {}}, 'passages', [{'text': '真实资料'}])
    assert payload['passages'] == [{'text': '真实资料'}]


# 验证大小超限时只记录一次可公开诊断并终止自动重试。
def test_harness_reports_safe_size_diagnostics_once_without_automatic_retry(monkeypatch):
    monkeypatch.setattr(get_settings(), 'model_stream_max_bytes', 120)
    upstream = serve(monkeypatch, [b': heartbeat\n\n'] * 20)
    trace = []
    # 收集结构化生成过程报告的跟踪事件。
    async def on_trace(value):
        trace.append(value)
    # 使用学术证据节点的连接和预算运行结构化生成，供测试捕获故障。
    async def run():
        return await structured_generate(connection=workflow.node_connection({'connection': connection()}, 'academic-evidence'),
            window=32768, messages=[{'role': 'system', 'content': 'JSON only'}, {'role': 'user', 'content': 'evidence'}],
            schema=EvidenceResult, decode=decode, normalize=lambda value: (value, []), on_trace=on_trace)
    with pytest.raises(ModelCallError) as failure:
        asyncio.run(run())
    assert failure.value.code == 'MODEL_STREAM_TOTAL_TOO_LARGE'
    assert len([item for item in trace if item['phase'] == 'model_started']) == 1
    assert trace[0]['max_output_tokens'] == 8192
    assert trace[-1]['diagnostics']['received_bytes'] > 120
    assert 'fixture-secret' not in json.dumps(trace) and upstream.closed


# 验证公开响应诊断会过滤未声明的字段值和自由文本。
def test_public_response_diagnostics_cannot_export_unknown_values_or_strings():
    assert response_diagnostics({'limit_kind': 'transport_bytes', 'limit': 100, 'received_bytes': 120,
        'max_output_tokens': True, 'line_bytes': -1, 'raw_response': 'fixture-secret', 'url': 'private', 'content_characters': 'secret'}) == {
            'limit_kind': 'transport_bytes', 'limit': 100, 'received_bytes': 120}
