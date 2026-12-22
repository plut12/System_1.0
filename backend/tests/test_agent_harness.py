# 用受控模型响应验证结构化文稿生成、输出修复与错误信息过滤。
import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.integrations.chat_stream import ollama_format
from app.integrations.models import ModelCallError, ModelConnection
from app.modules.academic.contracts import AcademicReview, AcademicSection
from app.modules.agents.harness import structured_generate
from app.modules.agents.manuscript.contracts import Manuscript, Outline
from app.modules.agents.manuscript.output import decode, normalize
from app.modules.agents.manuscript.pipeline import generate, prompt
from app.modules.skills import runtime
from tests.test_chat_runs import mocked
from tests.test_model_stream import ByteStream

BRIEF = {'title': '阶段汇报', 'requirements': '只用给定事实，缺少数据写待核实。', 'target_length': 500}


# 把受控模型正文编码为对应协议响应，交给真实解析器处理。
def reply(provider, value, finish='stop'):
    output = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if provider == 'ollama':
        raw = json.dumps({'message': {'content': output}, 'done': True, 'done_reason': finish}, ensure_ascii=False) + '\n'
    else:
        raw = 'data: ' + json.dumps({'choices': [{'delta': {'content': output}, 'finish_reason': finish}]}, ensure_ascii=False) + '\n\ndata: [DONE]\n\n'
    encoded = raw.encode()
    return httpx.Response(200, stream=ByteStream([encoded[i:i+19] for i in range(0, len(encoded), 19)]))


# 运行 Harness 的受控生成场景，采集真实校验和纠正过程。
def execute(provider='api', trace=None, window=32768):
    # 收集 Harness 过程事件供断言，输出结构不改变执行策略。
    async def on_trace(value):
        if trace is not None:
            trace.append(value)
    return asyncio.run(generate('planning', ModelConnection(provider, 'chat', 'http://model.test/v1', 'writer', max_tokens=3000, api_key='test-secret-key'),
        window, BRIEF, on_trace=on_trace))


# 验证两种真实模型协议传入结构化参数，并兼容允许的提纲对象形态。
@pytest.mark.parametrize('provider', ['api', 'ollama'])
def test_real_protocol_structured_parameters_and_object_outline_compatibility(monkeypatch, provider):
    calls, trace = [], []
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：两种真实模型协议传入结构化参数，并兼容允许的提纲对象形态。
    def handler(request):
        calls.append(json.loads(request.content))
        return reply(provider, {'sections': [{'heading': '项目进展', 'points': ['平台已建设', '数据待核实']}, {'title': '后续安排', 'content': '梳理下一阶段计划'}]})
    mocked(monkeypatch, handler)
    value, metrics = execute(provider, trace)
    assert value == {'sections': ['项目进展：平台已建设；数据待核实', '后续安排：梳理下一阶段计划']}
    assert metrics['attempts'] == 1 and metrics['repairs'] == 0 and metrics['normalizations'] == ['outline_section_object']
    assert calls[0]['format']['properties']['sections']['items']['type'] == 'string' if provider == 'ollama' else calls[0]['response_format'] == {'type': 'json_object'}
    assert (calls[0]['options']['num_predict'] if provider == 'ollama' else calls[0]['max_tokens']) == 2048
    assert trace[0]['phase'] == 'skill_loaded' and len(trace[0]['skill']['sha256']) == 64
    assert trace[-1]['phase'] == 'validated'


# 验证Schema 错误只纠正一次，反馈详情不泄露原始错误值。
def test_schema_feedback_repairs_once_and_never_exports_raw_error_values(monkeypatch):
    calls, trace = [], []
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：Schema 错误只纠正一次，反馈详情不泄露原始错误值。
    def handler(request):
        calls.append(json.loads(request.content))
        return reply('api', {'sections': [123], 'private-value': 'test-secret-key'}) if len(calls) == 1 else reply('api', {'sections': ['项目范围：待核实']})
    mocked(monkeypatch, handler)
    value, metrics = execute(trace=trace)
    assert value['sections'] == ['项目范围：待核实'] and metrics['repairs'] == 1 and len(calls) == 2
    feedback = json.loads(calls[1]['messages'][-1]['content'])
    assert any(issue['path'] == 'sections.0' for issue in feedback['validation_errors'])
    assert '<extra>' in [issue['path'] for issue in feedback['validation_errors']]
    assert 'test-secret-key' not in feedback['previous_output']
    assert 'test-secret-key' not in json.dumps(trace) and 'private-value' not in json.dumps(trace)
    assert [entry['phase'] for entry in trace].count('repair_started') == 1


# 验证持续无效输出在尝试上限内停止，仍保留安全诊断。
def test_persistent_invalid_output_is_bounded_and_preserves_diagnostics(monkeypatch):
    calls = []
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：持续无效输出在尝试上限内停止，仍保留安全诊断。
    def handler(request):
        calls.append(request)
        return reply('api', 'not-json')
    mocked(monkeypatch, handler)
    with pytest.raises(ModelCallError) as error:
        execute()
    assert len(calls) == 2 and error.value.code == 'AGENT_INVALID_OUTPUT'
    assert error.value.details == {'issues': [{'path': '$', 'code': 'json_object_invalid'}], 'attempts': 2}


# 验证只有明确拒绝结构化参数才触发一次兼容降级。
@pytest.mark.parametrize(('provider', 'rejection'), [
    ('api', {'message': 'Unsupported parameter: response_format'}),
    ('ollama', {'message': 'Unsupported parameter: format'}),
    ('ollama', json.dumps({'error': {'code': 400, 'message': 'Failed to initialize samplers: failed to parse grammar'}})),
])
def test_explicit_structured_rejection_falls_back_once(monkeypatch, provider, rejection):
    calls, trace = [], []
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：只有明确拒绝结构化参数才触发一次兼容降级。
    def handler(request):
        body = json.loads(request.content); calls.append(body)
        if 'format' in body or 'response_format' in body:
            return httpx.Response(400, json={'error': rejection})
        return reply(provider, {'sections': ['项目范围']})
    mocked(monkeypatch, handler)
    _, metrics = execute(provider, trace)
    assert len(calls) == 2 and metrics['output_mode'] == 'prompt_json'
    assert sum(entry['phase'] == 'compatibility_fallback' for entry in trace) == 1


@pytest.mark.parametrize('schema', [AcademicSection, AcademicReview])
def test_ollama_academic_long_text_is_checked_after_generation(monkeypatch, schema):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        text = '字' * (2001 if len(calls) == 1 else 2000)
        if schema is AcademicSection:
            field = body['format']['$defs']['BulletList']['properties']['items']['items']
            value = {'id': 'intro', 'heading': '背景', 'blocks': [{'type': 'list', 'items': [text]}]}
        else:
            field = body['format']['$defs']['ReviewFinding']['properties']['message']
            value = {'summary': '已审校', 'findings': [{'section_id': 'intro', 'severity': 'info', 'message': text}]}
        assert field['type'] == 'string' and field['minLength'] == 1 and 'maxLength' not in field
        assert '"maxLength":2000' in body['messages'][0]['content']
        return reply('ollama', value)

    mocked(monkeypatch, handler)
    _, metrics = asyncio.run(structured_generate(
        connection=ModelConnection('ollama', 'chat', 'http://model.test', 'writer'),
        window=32768, messages=[{'role': 'system', 'content': '按契约输出。'}, {'role': 'user', 'content': '背景'}],
        schema=schema, decode=decode, normalize=lambda value: (value, [])))
    assert len(calls) == 2 and metrics['repairs'] == 1 and metrics['output_mode'] == 'ollama_schema'
    issues = json.loads(calls[1]['messages'][-1]['content'])['validation_errors']
    assert any(issue['code'] == 'string_too_long' for issue in issues)


def test_ollama_format_preserves_literal_objects_and_canonical_limits():
    field = {'type': 'string', 'maxLength': 2000}
    schema = {'type': 'object', 'properties': {'default': field, 'value': {'const': field}}, 'examples': [field]}
    wire = ollama_format(schema)
    assert wire['properties']['default'] == {'type': 'string'}
    assert wire['properties']['value']['const'] == wire['examples'][0] == field
    assert schema['properties']['default']['maxLength'] == 2000


# 验证认证、限流及其他参数故障不会被误当格式问题自动重试。
@pytest.mark.parametrize('status', [400, 401, 429, 503])
def test_auth_rate_limit_and_other_parameter_failures_do_not_retry(monkeypatch, status):
    calls = []
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：认证、限流及其他参数故障不会被误当格式问题自动重试。
    def handler(request):
        calls.append(request)
        return httpx.Response(status, json={'error': {'message': 'model configuration invalid'}})
    mocked(monkeypatch, handler)
    with pytest.raises(ModelCallError):
        execute()
    assert len(calls) == 1


# 验证即使 JSON 可解析，截断终态仍不能作为完整文稿导出。
def test_truncated_valid_json_is_still_rejected_without_repair(monkeypatch):
    calls = []
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：即使 JSON 可解析，截断终态仍不能作为完整文稿导出。
    def handler(request):
        calls.append(request)
        return reply('api', {'sections': ['看似完整']}, finish='length')
    mocked(monkeypatch, handler)
    with pytest.raises(ModelCallError) as error:
        execute()
    assert error.value.code == 'AGENT_OUTPUT_TRUNCATED' and len(calls) == 1


# 验证文稿解析拒绝不完整 JSON、重复键和非有限数值。
@pytest.mark.parametrize('output', ['{"sections":[{"heading":"有效内层"}', '{"sections":["一"],"sections":["二"]}', '{"sections":[NaN]}'])
def test_decoder_rejects_partial_duplicate_and_non_finite_data(output):
    with pytest.raises(ValueError):
        decode(output)


# 验证只兼容完整代码围栏、允许的解释包装和已知文稿字段别名。
def test_complete_fence_and_explanation_adapters_and_document_aliases():
    value, changes = decode('```json\n{"sections":["范围"]}\n```')
    assert Outline.model_validate(value).sections == ['范围'] and changes == ['json_fence']
    assert decode('以下为结果：\n{"sections":["范围"]}\n请核对。')[1] == ['json_explanation']
    value, changes = normalize('drafting', {'title': '标题', 'sections': [{'title': '章节', 'content': ['段落一', '段落二']}]})
    assert len(Manuscript.model_validate(value).sections[0].blocks) == 2
    assert changes == ['section_content_paragraphs', 'section_title']
    value, _ = normalize('planning', {'sections': [{'heading': '章节', 'unknown': '不能静默删除'}]})
    with pytest.raises(ValidationError):
        Outline.model_validate(value)


# 验证运行使用冻结 Skill 包，且仅展开当前激活阶段的资源。
def test_skill_package_versions_are_frozen_and_only_active_stage_expands(monkeypatch):
    profile = runtime.freeze_runtime({'instructions': '团队指导', 'skills': [
        {'stage': 'planning', 'name': '规划定义', 'version': 3, 'instructions': '独有规划指导'},
        {'stage': 'drafting', 'name': '起草定义', 'version': 5, 'instructions': '独有起草指导'}]})
    saved = profile['skill_packages']['planning']['sha256']
    # 使重新读取技能包立即失败，证明执行使用既有冻结快照而非当前文件。
    monkeypatch.setattr(runtime, 'package', lambda _: (_ for _ in ()).throw(AssertionError('must use snapshot')))
    content = prompt('planning', BRIEF, definition=profile)[0]['content']
    assert '独有规划指导' in content and '独有起草指导' not in content and '团队指导' in content
    assert runtime.freeze_runtime(profile) is profile and runtime.activate(profile, 'planning')['sha256'] == saved


# 验证格式纠正与首次调用共用原始阶段预算。
def test_retry_shares_original_time_budget(monkeypatch):
    monkeypatch.setattr(get_settings(), 'agent_model_timeout_seconds', .8)
    calls = []
    # 单次响应能在预算内返回，两次响应的耗时之和超过预算。
    def handler(request):
        calls.append(request)
        return httpx.Response(200, stream=ByteStream([b'data: {"choices":[{"delta":{"content":"not-json"}}]}\n\ndata: [DONE]\n\n'], delay=.5))
    mocked(monkeypatch, handler)
    with pytest.raises(ModelCallError) as error:
        execute()
    assert error.value.code == 'AGENT_MODEL_TIMEOUT' and len(calls) == 2
