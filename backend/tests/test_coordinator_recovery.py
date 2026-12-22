"""验证协调器恢复时使用阶段预算和文件审阅工具，并限制输出失败后的重试。"""
import asyncio
import copy
import json
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.modules.agents import loop_model
from app.modules.agents.harness import safe_failure_details, structured_generate
from app.modules.agents.loop_contracts import Reflection
from app.modules.agents.loop_memory import durable_context
from app.workers import task_worker
from app.services import task_runs as runs
from tests.test_agent_harness import reply
from tests.test_autonomous_tasks import get
from tests.test_chat_runs import mocked
from tests.test_planning_runtime import approved, synthetic_snapshot


FILE_ID = '00000000-0000-0000-0000-000000000031'


# 将样本任务设为完成以构造已进入评审阶段的运行快照。
def reviewing_snapshot():
    snapshot = synthetic_snapshot()
    snapshot['state']['tasks'] = [{**item, 'status': 'completed'} for item in snapshot['state']['tasks']]
    snapshot['state']['artifacts'] = [{'id': FILE_ID, 'name': '完整文稿.md', 'status': 'ready'}]
    snapshot['latest_document'] = {'kind': 'assemble_document', 'action_id': FILE_ID,
                                   'file': {'id': FILE_ID}, 'needs_assembly': False}
    snapshot['agents'] = [{'key': 'reviewer', 'name': '通用审阅'}]
    return snapshot


# 验证阶段预算遵守模型上限，并据此重新构建上下文。
@pytest.mark.parametrize(('phase', 'configured', 'expected'), [
    ('planning', 4096, 1536), ('executing', 4096, 1536),
    ('reviewing', 4096, 2048), ('reviewing', 1024, 1024)])
def test_phase_budget_uses_model_cap_and_rebuilds_context(phase, configured, expected):
    snapshot = reviewing_snapshot() if phase == 'reviewing' else synthetic_snapshot()
    if phase == 'planning':
        snapshot['state']['approved_version'] = None
    snapshot['connection'] = replace(snapshot['connection'], max_tokens=configured)
    original = copy.deepcopy(snapshot['state'])
    loop_model.prepare_decision(snapshot)
    assert snapshot['_decision_connection'].max_tokens == expected
    assert snapshot['context_metrics']['max_output_tokens'] == expected
    assert snapshot['context_metrics']['budget_tokens'] == snapshot['window'] - expected - 1024
    assert snapshot['state'] == original


# 验证各阶段可分别配置预算。
def test_phase_budgets_are_configurable(monkeypatch):
    monkeypatch.setattr(get_settings(), 'agent_coordinator_review_tokens', 3072)
    snapshot = reviewing_snapshot()
    loop_model.prepare_decision(snapshot)
    assert snapshot['_decision_connection'].max_tokens == 3072


def novelty_snapshot(snapshot):
    snapshot['expert'] = {'name': '创新性评估专家', 'executor_key': 'workbuddy',
                          'package': {'name': 'lab-novelty-review', 'agent_name': 'lab-novelty-review'}}
    snapshot['window'] = 262144
    return snapshot


@pytest.mark.parametrize(('phase', 'window', 'cap', 'expected'), [
    ('planning', 262144, 65536, 1536), ('executing', 262144, 65536, 3072),
    ('reviewing', 262144, 65536, 4096), ('executing', 262144, 2048, 2048),
    ('executing', 16384, 4096, 1536),
])
def test_novelty_expert_reserves_output_within_model_window(phase, window, cap, expected):
    snapshot = novelty_snapshot(reviewing_snapshot() if phase == 'reviewing' else synthetic_snapshot())
    snapshot['window'] = window
    snapshot['connection'] = replace(snapshot['connection'], max_tokens=cap)
    if phase == 'planning':
        snapshot['state']['approved_version'] = None
    loop_model.prepare_decision(snapshot)
    assert snapshot['context_metrics']['max_output_tokens'] == expected


@pytest.mark.parametrize(('complete', 'reviewed', 'expected'), [
    (False, False, 1536), (True, False, 3072), (True, True, 1536),
])
def test_paper_reader_only_expands_output_when_a_new_report_can_be_written(complete, reviewed, expected):
    snapshot = synthetic_snapshot()
    snapshot['window'] = 65536
    snapshot['expert'] = {'name': '论文精读专家', 'executor_key': 'workbuddy',
                          'package': {'name': 'lab-close-reading', 'agent_name': 'lab-close-reading'}}
    snapshot['request']['attachments'] = [{'id': FILE_ID, 'sha256': 'a' * 64}]
    snapshot['file_read_progress'] = [{'file_id': FILE_ID, 'sha256': 'a' * 64, 'complete': complete}]
    snapshot['state']['reviewed'] = reviewed
    messages, _ = loop_model.prepare_decision(snapshot)
    assert snapshot['_decision_connection'].max_tokens == expected
    assert '按偏移定向回读' in messages[0]['content']


@pytest.mark.parametrize(('maximum', 'expected'), [(65536, [3072, 4096]), (3072, [3072, 3072])])
def test_novelty_retry_requests_one_compact_action_within_shared_deadline(maximum, expected):
    snapshot = novelty_snapshot(synthetic_snapshot())
    snapshot['connection'] = replace(snapshot['connection'], max_tokens=maximum)
    calls = []

    async def stream(connection, messages, *, budget, **kwargs):
        calls.append((connection.max_tokens, budget, messages))
        if len(calls) == 1:
            await asyncio.sleep(.03)
            yield {'type': 'delta', 'text': 'PARTIAL_ACTION'}
            yield {'type': 'result', 'finish_reason': 'length'}
        else:
            yield {'type': 'delta', 'text': json.dumps({'action': 'update_tasks', 'summary': '记录进度',
                'changes': [{'task_id': snapshot['state']['tasks'][0]['id'], 'status': 'completed'}]})}
            yield {'type': 'result', 'finish_reason': 'stop'}

    snapshot['_stream'] = stream
    assert asyncio.run(loop_model.decide(snapshot)).action == 'update_tasks'
    assert [item[0] for item in calls] == expected
    assert 0 < calls[1][1] < calls[0][1] <= 270
    assert calls[0][1] > 260
    assert loop_model.NOVELTY_RETRY in calls[1][2][-1]['content']
    assert 'PARTIAL_ACTION' not in json.dumps(calls[1][2])
    assert snapshot['_model_attempts'][1]['previous_finish_reason'] == 'length'


# 验证评审阶段排除无变化的更新和缺少可用工具的评审选项。
def test_review_schema_excludes_noop_updates_and_toolless_reviewer():
    snapshot = reviewing_snapshot()
    messages, schema = loop_model.prepare_decision(snapshot)
    branches = schema.model_json_schema()['anyOf']
    actions = {item['properties']['action']['const'] for item in branches}
    assert not {'update_tasks', 'delegate'} & actions
    review = next(item for item in branches if item['properties']['action']['const'] == 'reflect')
    assert review['properties']['arguments']['properties'] == {'candidate_file_id': {'type': 'string', 'enum': [FILE_ID]}}
    assert all(item['properties']['summary']['maxLength'] == 200 for item in branches)
    assert not json.loads(messages[1]['content'])['available_agents']


# 验证新增章节后必须先组装文稿，并向模型提供组装工具。
def test_new_section_requires_assembly_before_review_and_projects_assembly_tool():
    from app.modules.agents.loop_tools import AssembleDocument, ExportInput, WriteDocumentSection
    snapshot = reviewing_snapshot()
    snapshot['latest_document'].update(kind='write_document_section', needs_assembly=True)
    snapshot['tools'] = [{'name': name, 'parameters': dto.model_json_schema()} for name, dto in (
        ('write_document_section', WriteDocumentSection), ('assemble_document', AssembleDocument),
        ('export_document', ExportInput))]
    messages, schema = loop_model.prepare_decision(snapshot)
    assert schema.allowed_tool_names == {'write_document_section', 'assemble_document'}
    assert not any(item['properties']['action']['const'] == 'reflect' for item in schema.schema['anyOf'])
    assert json.loads(messages[1]['content'])['document_delivery']['needs_assembly'] is True


# 验证最新修订与已组装草稿分别记录，避免未组装修改覆盖草稿。
def test_latest_document_state_tracks_revision_without_replacing_assembled_draft():
    # 构造关联生成文件的已完成工具动作，用于重建文稿状态。
    def action(index, name):
        return SimpleNamespace(id=UUID(int=index), name=name, kind='tool', status='completed',
                               arguments={'title': '章节'}, result={'file': {'id': str(UUID(int=index))}})
    single = durable_context([action(1, 'write_document_section')])
    assert single['latest_document']['needs_assembly'] is False
    result = durable_context([action(1, 'write_document_section'), action(2, 'assemble_document'),
                              action(3, 'write_document_section')])
    assert result['working_draft']['file']['id'] == str(UUID(int=2))
    assert result['latest_document']['needs_assembly'] is True
    assert result['latest_document']['file']['id'] == str(UUID(int=3))


# 验证截断后使用新输入预算重试一次，并丢弃不完整的 JSON。
@pytest.mark.parametrize('expert', [False, True])
def test_truncation_retries_once_with_new_input_budget_and_no_partial_json(monkeypatch, expert):
    snapshot = reviewing_snapshot()
    if expert:
        snapshot['expert'] = {'name': '专家', 'instructions': '按证据完成', 'package': {}}
        snapshot['state']['plan_approval'] = 'automatic'
    calls = []
    # 记录连续模型请求的请求体，供测试对比重试前后的预算和内容。
    def provider(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return reply('ollama', 'PRIVATE-PARTIAL-JSON', finish='length')
        assert 'PRIVATE-PARTIAL-JSON' not in json.dumps(body)
        return reply('ollama', {'action': 'reflect', 'summary': '审查完整文件',
                                 'arguments': {'candidate_file_id': FILE_ID}})
    mocked(monkeypatch, provider)
    value = asyncio.run(loop_model.decide(snapshot))
    assert value.action == 'reflect'
    assert [body['options']['num_predict'] for body in calls] == [2048, 4096]
    assert snapshot['context_metrics']['max_output_tokens'] == 4096
    assert snapshot['context_metrics']['budget_tokens'] == snapshot['window'] - 4096 - 1024
    assert snapshot['model_metrics']['output_retries'] == 1
    assert [entry['outcome'] for entry in snapshot['_model_attempts']] == ['truncated', 'complete']


# 验证持续截断受重试次数与模型上限共同限制。
@pytest.mark.parametrize(('model_cap', 'call_count'), [(4096, 2), (2048, 1)])
def test_persistent_truncation_is_bounded_by_retry_count_and_model_cap(monkeypatch, model_cap, call_count):
    snapshot = reviewing_snapshot()
    snapshot['connection'] = replace(snapshot['connection'], max_tokens=model_cap)
    calls = []
    # 持续返回因长度截断的部分结果，以测试重试停止条件。
    def provider(request):
        calls.append(request)
        return reply('ollama', 'PRIVATE-PARTIAL', finish='length')
    mocked(monkeypatch, provider)
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(loop_model.decide(snapshot))
    details = safe_failure_details(caught.value.details)
    assert caught.value.code == 'AGENT_OUTPUT_TRUNCATED' and len(calls) == call_count
    assert details['max_output_tokens'] == model_cap
    assert details['finish_reason'] == 'length' and details['model_phase'] == 'reviewing'
    assert details['received_characters'] == len('PRIVATE-PARTIAL')
    assert 'PRIVATE' not in json.dumps(details)


# 验证缺少结束结果的流按未完成处理，且不触发输出扩容重试。
def test_missing_result_is_incomplete_and_never_output_retried():
    calls = []
    # 只发送文本增量而不发送最终结果，模拟提前结束的流。
    async def stream(*args, **kwargs):
        calls.append(args)
        yield {'type': 'delta', 'text': 'PRIVATE-INCOMPLETE'}
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(structured_generate(connection=synthetic_snapshot()['connection'], window=32768,
            messages=[{'role': 'system', 'content': 'JSON'}], schema=Reflection, decode=loop_model.decode,
            normalize=lambda value: (value, []), stream=stream, output_retry_limit=8192,
            prepare_retry=lambda limit: pytest.fail('Incomplete stream must not increase output budget')))
    assert caught.value.code == 'AGENT_RESPONSE_INCOMPLETE' and len(calls) == 1
    assert caught.value.details['received_characters'] == len('PRIVATE-INCOMPLETE')


# 验证认证失败直接返回，不重试模型请求。
def test_authentication_failure_is_not_retried(monkeypatch):
    import httpx
    calls = []
    # 记录请求并模拟模型服务返回认证失败。
    def provider(request):
        calls.append(request)
        return httpx.Response(401, json={'error': 'PRIVATE-AUTH'})
    mocked(monkeypatch, provider)
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(loop_model.decide(reviewing_snapshot()))
    assert caught.value.code == 'MODEL_AUTH_FAILED' and len(calls) == 1
    assert 'PRIVATE' not in json.dumps(safe_failure_details(caught.value.details))


# 验证输出恢复在第二次请求前重新校验上下文容量。
def test_output_recovery_checks_new_context_capacity_before_second_dispatch(monkeypatch):
    calls = []
    # 模拟因长度限制而结束的流，并记录是否发生再次调用。
    async def stream(*args, **kwargs):
        calls.append(args)
        yield {'type': 'result', 'finish_reason': 'length'}
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(structured_generate(connection=replace(synthetic_snapshot()['connection'], max_tokens=512),
            window=8192, messages=[{'role': 'system', 'content': 'JSON'}], schema=Reflection,
            decode=loop_model.decode, normalize=lambda value: (value, []), stream=stream,
            output_retry_limit=1024,
            prepare_retry=lambda limit: [{'role': 'system', 'content': 'X' * 20000}]))
    assert caught.value.code == 'AGENT_CONTEXT_TOO_LARGE' and len(calls) == 1


# 验证 Ollama 流中断具有独立错误类型，且不会自动重试。
def test_interrupted_ollama_stream_has_distinct_error_and_no_retry(monkeypatch):
    import httpx
    from tests.test_model_stream import ByteStream
    calls = []
    # 仅返回未完成的 Ollama 数据帧，模拟连接提前结束。
    def provider(request):
        calls.append(request)
        return httpx.Response(200, stream=ByteStream([b'{"message":{"content":"partial"},"done":false}\n']))
    mocked(monkeypatch, provider)
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(loop_model.decide(reviewing_snapshot()))
    assert caught.value.code == 'AGENT_RESPONSE_INCOMPLETE' and len(calls) == 1


# 验证输出重试沿用原始截止时间。
def test_output_retry_keeps_the_original_deadline(monkeypatch):
    monkeypatch.setattr(get_settings(), 'agent_model_timeout_seconds', 1)
    calls = []
    # 记录每次调用预算并延迟响应，以检查重试剩余时间。
    async def stream(*args, **kwargs):
        calls.append(kwargs['budget'])
        await asyncio.sleep(.05 if len(calls) == 1 else 2)
        yield {'type': 'result', 'finish_reason': 'length'}
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(structured_generate(connection=replace(synthetic_snapshot()['connection'], max_tokens=512),
            window=32768, messages=[{'role': 'system', 'content': 'JSON'}], schema=Reflection,
            decode=loop_model.decode, normalize=lambda value: (value, []), stream=stream,
            output_retry_limit=1024, prepare_retry=lambda limit: [{'role': 'system', 'content': 'JSON'}]))
    assert caught.value.code == 'AGENT_MODEL_TIMEOUT' and len(calls) == 2
    assert calls[1] < calls[0]


@pytest.mark.parametrize('upstream_timeout', [False, True])
def test_timeout_records_second_attempt_and_stream_state(upstream_timeout):
    snapshot = novelty_snapshot(synthetic_snapshot())
    snapshot['_model_timeout_seconds'] = .2
    calls = []

    async def stream(*args, **kwargs):
        calls.append(kwargs['budget'])
        yield {'type': 'delta', 'text': 'UNSAFE_PARTIAL_TEXT', 'first_content_ms': 2}
        if len(calls) == 1:
            yield {'type': 'result', 'finish_reason': 'length'}
        elif upstream_timeout:
            raise ModelCallError('MODEL_TIMEOUT', 'UNSAFE_SERVER_ERROR')
        else:
            await asyncio.sleep(2)

    snapshot['_stream'] = stream
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(loop_model.decide(snapshot))
    assert caught.value.code == 'AGENT_MODEL_TIMEOUT'
    assert [item['outcome'] for item in snapshot['_model_attempts']] == ['truncated', 'timeout']
    details = safe_failure_details(caught.value.details)
    assert details['previous_finish_reason'] == 'length' and details['stream_state'] == 'streaming'
    assert details['output_retries'] == 1 and details['attempts'] == 2
    assert details['first_content_ms'] == 2 and details['stage_timeout_ms'] == 200
    assert 'UNSAFE_' not in json.dumps(details)
    assert '截断' in runs.failure_message(caught.value.code, details)


# 验证工作进程保存两次失败尝试及可公开的诊断字段。
def test_worker_persists_both_failed_attempts_and_safe_diagnostics(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine)
    mocked(monkeypatch, lambda request: reply('api', 'PRIVATE-PARTIAL', finish='length'))
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(task_worker.execute(job))
    runs.finish_error(job, caught.value.code, caught.value.details)
    result = get(member, created['id'])
    measured = [event for event in result['events'] if event['type'] == 'model_measured']
    assert len(measured) == 2 and all(event['metrics']['outcome'] == 'truncated' for event in measured)
    assert result['last_error_details']['max_output_tokens'] == 2048
    assert result['last_error_details']['model_phase'] == 'executing'
    assert result['can_retry'] and not result['actions']
    assert 'PRIVATE' not in json.dumps(result)


# 验证工作进程不会执行残缺动作，并且只请求一次授权。
def test_worker_never_executes_partial_action_and_requests_permission_once(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine)
    calls = []
    # 先返回截断的工具动作，再响应恢复请求，以检查执行次数。
    def provider(request):
        calls.append(request)
        if len(calls) == 1:
            return reply('api', '{"action":"tool","name":"save_markdown"', finish='length')
        return reply('api', {'action': 'tool', 'name': 'web_search', 'summary': '申请真实检索许可',
                             'arguments': {'query': 'bounded recovery', 'source': 'crossref', 'limit': 1}})
    mocked(monkeypatch, provider)
    asyncio.run(task_worker.execute(job))
    result = get(member, created['id'])
    assert len(calls) == 2 and len(result['actions']) == 1
    assert result['status'] == 'waiting_tool' and result['actions'][0]['status'] == 'pending'
    assert result['actions'][0]['name'] == 'web_search'
