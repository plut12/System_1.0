"""复现公开评审批次的失败输入，检查畸形工具参数、动作修复及报告生成。"""
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.core.config import get_settings
from app.integrations import chat_stream
from app.integrations.models import ModelCallError, ModelConnection
from app.modules.agents import loop_model
from app.modules.agents.harness import OutputFailure
from app.modules.evaluations.sandbox import Sandbox
from app.services import evaluations as service
from tests.test_agent_harness import reply
from tests.test_chat_runs import mocked
from tests.test_evaluations import setup, create, work
from tests.test_model_stream import ByteStream


# 用受控专家指令、样本材料及事件接口创建评测沙箱。
def sandbox(**config):
    # 提供沙箱所需的异步事件接口，此场景不收集事件。
    async def emit(*args):
        pass
    return Sandbox({'name': 'review', 'instructions': '依据论文审稿', 'skills': []},
        {'id': 'sample', 'prompt': '审查材料', 'material': '原文材料'},
        dict(timeout_seconds=30, model_timeout_seconds=10, max_rounds=8, max_calls=8, token_budget=200000, **config),
        ModelConnection('api', 'chat', 'http://model.test/v1', 'test', max_tokens=8192, context_window_tokens=65536), emit)


# 验证嵌套工具动作会在执行前修正为可校验的格式。
def test_nested_tool_action_is_repaired_before_execution(monkeypatch):
    box, bodies = sandbox(), []
    # 记录模型请求并返回需要解包的读取动作。
    def handler(request):
        bodies.append(json.loads(request.content))
        fields = {'name': 'read_file', 'arguments': {'file_id': box.material_id}}
        return reply('api', {'action': 'tool', 'summary': '读取', **({'arguments': fields} if len(bodies) == 1 else fields)})
    mocked(monkeypatch, handler)
    # 从沙箱快照生成决策并执行工具，核对实际动作结果。
    async def run():
        snapshot = box.snapshot(0)
        action = await loop_model.decide(snapshot)
        await box.tool(action, snapshot)
    asyncio.run(run())
    assert len(bodies) == 2 and box.usage['calls'] == 2
    assert any(e['type'] == 'model_diagnostic' and e['data']['phase'] == 'repair_started' for e in box.events)
    assert not any(e['type'] == 'tool_denied' for e in box.events)
    assert box.events[-1]['data']['material_read']


# 验证错误参数不会被静默改写或消耗有效工具轮次。
def test_malformed_arguments_do_not_consume_tool_rounds_or_get_silently_rewritten(monkeypatch):
    box, calls = sandbox(), []
    # 持续返回不匹配的嵌套参数以检查校验失败的处理。
    def handler(request):
        calls.append(1)
        return reply('api', {'action': 'tool', 'summary': '读取', 'name': 'read_file',
            'arguments': {'name': 'read_file', 'arguments': {'file_id': box.material_id}}})
    mocked(monkeypatch, handler)
    with pytest.raises(OutputFailure) as error:
        asyncio.run(loop_model.decide(box.snapshot(0)))
    assert error.value.code == 'AGENT_INVALID_OUTPUT' and len(calls) == 2
    assert not any(e['type'].startswith('tool_') for e in box.events)


# 验证报告文件名不能作为登记的工具名称执行。
def test_report_filename_cannot_be_executed_as_a_tool_name(monkeypatch):
    box, calls = sandbox(), []
    # 先将报告文件名放入工具名，随后返回修正结果。
    def handler(request):
        calls.append(json.loads(request.content))
        return reply('api', {'action': 'tool', 'summary': '保存报告',
            'name': '审稿意见_测试论文' if len(calls) == 1 else 'save_markdown',
            'arguments': {'name': '审稿意见.md', 'content': '完整正文'}})
    mocked(monkeypatch, handler)
    # 从当前沙箱快照取得决策并提交给工具执行入口。
    async def run():
        snapshot = box.snapshot(0)
        await box.tool(await loop_model.decide(snapshot), snapshot)
    asyncio.run(run())
    assert len(calls) == 2 and box.artifacts()[0]['content'] == '完整正文'
    assert not any(e['type'] == 'tool_denied' for e in box.events)


# 验证被截断的报告只紧凑重试一次，且不保存残缺正文。
def test_truncated_report_gets_one_compact_regeneration_and_partial_is_not_saved(monkeypatch):
    box, calls = sandbox(), []
    # 先返回长度截断，再提供恢复结果，并保存请求供断言。
    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return reply('api', 'PRIVATE-PARTIAL-REPORT', finish='length')
        assert 'PRIVATE-PARTIAL-REPORT' not in json.dumps(calls[-1])
        assert '长度截断' in calls[-1]['messages'][-1]['content']
        assert calls[-1]['max_tokens'] == calls[0]['max_tokens'] == 8192
        return reply('api', {'action': 'tool', 'summary': '保存', 'name': 'save_markdown',
            'arguments': {'name': '审稿.md', 'content': '完整且精简的审稿正文'}})
    mocked(monkeypatch, handler)
    # 运行报告保存动作，使测试能检查真正写入的文件。
    async def run():
        snapshot = box.snapshot(0)
        await box.tool(await loop_model.decide(snapshot), snapshot)
    asyncio.run(run())
    assert len(calls) == 2 and box.artifacts()[0]['content'] == '完整且精简的审稿正文'


# 验证紧凑重试仍被截断时立即停止。
def test_repeated_truncation_stops_after_one_compact_retry(monkeypatch):
    box, calls = sandbox(), []
    # 每次都返回长度受限的部分文本，并记录尝试次数。
    def handler(request):
        calls.append(1)
        return reply('api', 'partial', finish='length')
    mocked(monkeypatch, handler)
    with pytest.raises(OutputFailure) as error:
        asyncio.run(loop_model.decide(box.snapshot(0)))
    assert error.value.code == 'AGENT_OUTPUT_TRUNCATED' and len(calls) == 2 and not box.artifacts()


# 验证评测自己的截止时间优先于生产环境的默认时限。
def test_evaluation_deadline_overrides_production_180_second_setting(monkeypatch):
    monkeypatch.setattr(get_settings(), 'agent_model_timeout_seconds', .01)
    box, budgets = sandbox(), []
    # 记录传入的执行预算，并延迟响应以触发评测截止条件。
    async def slow(connection, messages, **kwargs):
        budgets.append(kwargs['budget'])
        await asyncio.sleep(.04)
        yield {'type': 'delta', 'text': json.dumps({'action': 'tool', 'summary': '读取',
            'name': 'read_file', 'arguments': {'file_id': box.material_id}})}
        yield {'type': 'result', 'finish_reason': 'stop'}
    box.upstream = slow
    action = asyncio.run(loop_model.decide(box.snapshot(0)))
    assert action.name == 'read_file' and 9 < budgets[0] <= 10


# 验证来源元数据独立于执行器指纹，执行代码变化仍使指纹失效。
def test_source_metadata_is_independent_but_executor_changes_still_invalidate(monkeypatch):
    before = service.runtime_digest()
    original = Path.read_bytes
    # 只改变来源元数据模块的模拟读取结果，检查指纹的覆盖范围。
    def source_change(path):
        return original(path) + (b'\n# source type added' if path.name == 'provenance.py' else b'')
    monkeypatch.setattr(Path, 'read_bytes', source_change)
    assert service.runtime_digest() == before
    # 只改变沙箱执行器的模拟读取结果，检查运行指纹能否识别。
    def code_change(path):
        return original(path) + (b'\n# executor changed' if path.name == 'sandbox.py' else b'')
    monkeypatch.setattr(Path, 'read_bytes', code_change)
    assert service.runtime_digest() != before


# 验证旧进程不能为新磁盘代码出具有效的执行证明。
def test_stale_api_and_worker_cannot_certify_new_disk_code(environment, owner_engine, monkeypatch):
    admin, agent, model, dataset = setup(environment)
    run, body = create(admin, agent, model, dataset)
    calls = []
    mocked(monkeypatch, lambda request: calls.append(request))
    monkeypatch.setattr(service, 'LOADED_RUNTIME_DIGEST', 'stale-worker-code')
    response = admin.post('/api/v1/evaluations/runs', json={**body, 'client_request_id': str(uuid4())})
    assert response.status_code == 409 and response.json()['error']['code'] == 'EVALUATION_RUNTIME_RESTART_REQUIRED'
    work(environment, owner_engine)
    trial = admin.get('/api/v1/evaluations/runs/' + run['id']).json()['trials'][0]
    assert trial['error_code'] == 'EVAL_RUNTIME_CHANGED' and not calls


# 验证失败分类以及公开诊断保留的校验信息。
@pytest.mark.parametrize('code,outcome', [('AGENT_MODEL_TIMEOUT', 'timeout'), ('AGENT_INVALID_OUTPUT', 'task_fail')])
def test_failure_classification_and_safe_validation_details(environment, owner_engine, monkeypatch, code, outcome):
    admin, agent, model, dataset = setup(environment)
    run, _ = create(admin, agent, model, dataset)
    # 构造同时包含允许与受限字段的模型错误，以检查诊断过滤。
    async def failing(snapshot):
        raise ModelCallError(code, 'safe', details={'issues': [{'path': 'arguments.file_id', 'code': 'missing'}],
            'attempts': 2, 'previous_output': 'private-provider-output'})
    monkeypatch.setattr(loop_model, 'decide', failing)
    work(environment, owner_engine)
    trial = admin.get('/api/v1/evaluations/runs/' + run['id']).json()['trials'][0]
    assert trial['outcome'] == outcome
    events = admin.get('/api/v1/evaluations/trials/' + trial['id'] + '/events').json()['items']
    failure = next(e['data'] for e in events if e['type'] == 'failed')
    assert failure['details']['issues'][0]['path'] == 'arguments.file_id'
    assert 'private-provider-output' not in json.dumps(events)


# 将一组 JSON 帧编码为事件流，按场景决定是否附加结束帧。
def sse(frames, *, done=True):
    raw = ''.join('data: ' + json.dumps(f) + '\n\n' for f in frames) + ('data: [DONE]\n\n' if done else '')
    return httpx.Response(200, stream=ByteStream([raw.encode()[i:i+17] for i in range(0, len(raw.encode()), 17)]))


# 验证用量在候选帧或空候选的尾帧中都能正确计量。
@pytest.mark.parametrize('tail', [False, True])
def test_api_usage_is_measured_in_choice_or_empty_tail_frame(monkeypatch, tail):
    frames = [{'choices': [{'delta': {'content': 'result'}, 'finish_reason': 'length'}]}]
    usage = {'prompt_tokens': 124, 'completion_tokens': 37}
    if tail:
        frames.append({'choices': [], 'usage': usage})
    else:
        frames[0]['usage'] = usage
    # 核对请求开启流式用量报告，再返回指定响应帧。
    def handler(request):
        assert json.loads(request.content)['stream_options'] == {'include_usage': True}
        return sse(frames)
    mocked(monkeypatch, handler)
    # 完整消费模型流，使测试能够查看最终用量事件。
    async def run():
        return [e async for e in chat_stream.stream_chat(ModelConnection('api', 'chat', 'http://model.test', 'test'), [])]
    result = asyncio.run(run())[-1]
    assert result['finish_reason'] == 'length'
    assert result['diagnostics']['input_tokens'] == 124 and result['diagnostics']['output_tokens'] == 37


# 验证用量缺失或无效时保留保守预算。
@pytest.mark.parametrize('usage', [{'prompt_tokens': True, 'completion_tokens': 1},
    {'prompt_tokens': -1, 'completion_tokens': 2}, {'prompt_tokens': 1}, None])
def test_bad_or_missing_usage_keeps_conservative_reserve(monkeypatch, usage):
    mocked(monkeypatch, lambda request: sse([{'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}], 'usage': usage}]))
    box = sandbox()
    # 消费沙箱计量流，以核对结束后的预算余额。
    async def run():
        return [e async for e in box.metered_stream(box.connection, [])]
    asyncio.run(run())
    assert box.usage['measured_calls'] == 0 and box.usage['charged_tokens'] >= 8192


# 验证上游明确拒绝用量选项时只做一次兼容性回退。
def test_explicit_usage_option_rejection_has_one_compatible_fallback(monkeypatch):
    bodies = []
    # 先拒绝流式用量选项，再接收回退请求并记录差异。
    def handler(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(400, json={'error': {'message': 'stream_options is unsupported'}})
        assert 'stream_options' not in bodies[-1]
        return sse([{'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}])
    mocked(monkeypatch, handler)
    # 消费经过兼容回退的模型流并收集事件。
    async def run():
        return [e async for e in chat_stream.stream_chat(ModelConnection('api', 'chat', 'http://model.test', 'test'), [])]
    assert asyncio.run(run())[-1]['type'] == 'result' and len(bodies) == 2


# 验证流未正常结束时不按已报告的用量结算。
def test_incomplete_stream_does_not_settle_reported_usage(monkeypatch):
    mocked(monkeypatch, lambda request: sse([{'choices': [{'delta': {'content': 'partial'}}],
        'usage': {'prompt_tokens': 10, 'completion_tokens': 2}}], done=False))
    box = sandbox()
    # 消费未完整结束的计量流，使测试核对预算预留。
    async def run():
        return [e async for e in box.metered_stream(box.connection, [])]
    with pytest.raises(ModelCallError) as error:
        asyncio.run(run())
    assert error.value.code == 'MODEL_STREAM_INCOMPLETE'
    assert box.usage['measured_calls'] == 0 and box.usage['charged_tokens'] >= 8192
