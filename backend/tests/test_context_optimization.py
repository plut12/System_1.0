"""验证章节发布失败后的检查点复用、工具描述裁剪及模型用量指标的处理。"""
import asyncio
import copy
import json
from time import monotonic
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import FileAsset
from app.models.tasks import TaskAction, TaskJob, TaskRun
from app.integrations.models import ModelCallError
from app.modules.agents import document_workspace as documents, loop_model, research_budget
from app.modules.agents.decision_schema import DecisionSchema
from app.modules.agents.harness import safe_failure_details
from app.modules.agents.loop_contracts import LoopAction
from app.modules.agents.model_metrics import safe_metrics
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import get
from tests.test_chat_runs import mocked
from tests.test_model_stream import ByteStream
from tests.test_planning_documents import stage
from tests.test_planning_runtime import approved, synthetic_snapshot


# 验证发布失败后能复用已经生成的章节，不重复调用模型。
@pytest.mark.parametrize('failure_stage', ['artifact_upload', 'artifact_publish'])
def test_generated_section_survives_publication_failure_without_regeneration(environment, owner_engine, monkeypatch, failure_stage):
    member, created, job = approved(environment, owner_engine)
    calls = []
    content = '## 可恢复正文\n\n' + '保存故障不会导致已经生成的正文丢失。' * 70
    from tests.test_autonomous_tasks import reply
    # 记录章节模型调用并返回指定正文，用调用次数核对是否重复生成。
    def provider(request):
        calls.append(request)
        return reply(content)
    mocked(monkeypatch, provider)
    job, snapshot, action = stage(member, owner_engine, job, 'write_document_section', {
        'title': '保存恢复', 'instructions': '生成完整章节后保存', 'target_characters': 1000})
    with monkeypatch.context() as failure:
        if failure_stage == 'artifact_upload':
            from app.modules.agents import loop_tools
            class BrokenStorage:
                # 模拟存储写入失败，并检查底层私有错误不会公开。
                def put_object(self, *args, **kwargs):
                    raise OSError('PRIVATE STORAGE HOST AND PASSWORD')
                # 为故障场景提供无副作用的对象删除接口。
                def remove_object(self, *args):
                    pass
            failure.setattr(loop_tools, 'object_storage', BrokenStorage)
        else:
            original = Session.flush
            # 仅在新增文件记录刷新时抛出数据库错误，其余刷新沿用原行为。
            def broken_flush(db, *args, **kwargs):
                if any(isinstance(row, FileAsset) for row in db.new):
                    raise OperationalError('PRIVATE SQL', {'secret': 'PRIVATE'}, SimpleNamespace(sqlstate='08006'))
                return original(db, *args, **kwargs)
            failure.setattr(Session, 'flush', broken_flush)
        with pytest.raises(ModelCallError) as caught:
            asyncio.run(task_worker.execute(job))
        assert caught.value.details['stage'] == failure_stage
        assert caught.value.code == ('TASK_STORAGE_FAILED' if failure_stage == 'artifact_upload' else 'TASK_PUBLICATION_FAILED')
        runs.finish_error(job, caught.value.code, caught.value.details)
    failed = get(member, created['id'])
    assert failed['status'] == 'failed' and failed['can_retry']
    assert failed['last_error_details']['stage'] == failure_stage
    assert 'PRIVATE' not in json.dumps(failed)
    with Session(owner_engine) as db:
        assert db.get(FileAsset, action['id']) is None
        assert db.get(TaskAction, action['id']).result['document_section']['content'] == content
    assert member.post(f'/api/v1/task-runs/{created["id"]}/retry').status_code == 200
    job = task_worker.claim(owner_engine, org_id=job['org_id'])
    resumed = runs.snapshot(job)
    assert resumed['pending']['id'] == action['id']
    runs.start_action(job)
    from app.modules.agents import loop_tools
    result = asyncio.run(loop_tools.execute(job, resumed, resumed['pending']))
    runs.finish_action(job, action['id'], result)
    assert len(calls) == 1
    assert member.get(f'/api/v1/files/{result["file"]["id"]}/download').content.decode('utf-8') == content
    assert get(member, created['id'])['state']['approved_version'] == failed['state']['approved_version']


# 验证阶段投影裁剪工具模式时保留不可更改的要求。
def test_stage_projection_prunes_schema_and_keeps_immutable_requirements():
    from app.modules.agents.loop_tools import ReadFile, Search, WriteDocumentSection, AssembleDocument
    snapshot = synthetic_snapshot()
    snapshot['state']['observations'][-1]['name'] = 'write_document_section'
    snapshot['tools'] = [{'name': name, 'parameters': dto.model_json_schema()} for name, dto in
                         [('web_search', Search), ('read_file', ReadFile), ('write_document_section', WriteDocumentSection),
                          ('assemble_document', AssembleDocument)]]
    original = copy.deepcopy(snapshot['state'])
    messages, schema = loop_model.prepare_decision(snapshot)
    payload = json.loads(messages[1]['content'])
    assert schema.allowed_tool_names == {'write_document_section', 'assemble_document'}
    assert {tool['name'] for tool in payload['discoverable_tools']} == {'read_file', 'web_search'}
    assert snapshot['_decision_connection'].max_tokens == 1536 and snapshot['connection'].max_tokens == 4096
    assert snapshot['context_metrics']['estimated_tokens'] < 16000
    assert payload['tasks'] == original['tasks'] and snapshot['state'] == original
    assert payload['evidence_count'] == 24 and len(payload['evidence']) == 4
    assert len(payload['observations']) == 3
    definition = schema.model_json_schema()
    assert 'Question' in definition['$defs'] and 'Arguments_web_search' not in definition['$defs']
    assert any(branch['properties']['action']['const'] == 'focus_tools' for branch in definition['anyOf'])
    snapshot['state']['approved_version'] = None
    planning_messages, _ = loop_model.prepare_decision(snapshot)
    assert snapshot['_decision_connection'].max_tokens == 1536
    assert not json.loads(planning_messages[1]['content'])['available_tools']


# 验证聚焦工具不会授予额外权限，也不会重置研究进度。
def test_tool_focus_does_not_grant_permission_or_reset_research(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    before = get(member, created['id'])
    runs.apply_action(job, LoopAction(action='focus_tools', summary='加载文件读取参数', arguments={'tools': ['read_file']}))
    focused = runs.snapshot(job)
    assert DecisionSchema(focused).allowed_tool_names == {'read_file'}
    after = get(member, created['id'])
    assert after['actions'] == before['actions'] and after['state']['grants'] == before['state']['grants']
    assert after['state']['runtime'].get('research') == before['state']['runtime'].get('research')
    with pytest.raises(ModelCallError):
        runs.apply_action(job, LoopAction(action='focus_tools', summary='非法能力', arguments={'tools': ['shell']}))
    with pytest.raises(ModelCallError):
        runs.apply_action(job, LoopAction(action='focus_tools', summary='重复加载', arguments={'tools': ['read_file']}))


# 验证研究关闭后不能通过改变工具焦点重新进入。
def test_closed_research_has_no_focus_escape():
    from app.modules.agents.loop_tools import Search, WriteDocumentSection
    snapshot = synthetic_snapshot()
    research_budget.close_for_recovery(snapshot['state'])
    snapshot['state']['_research']['unique_sources'] = 8
    snapshot['tools'] = [{'name': 'web_search', 'parameters': Search.model_json_schema()},
                         {'name': 'write_document_section', 'parameters': WriteDocumentSection.model_json_schema()}]
    schema = DecisionSchema(snapshot)
    assert schema.allowed_tool_names == {'write_document_section'}
    assert all(branch['properties']['action']['const'] != 'focus_tools' for branch in schema.schema['anyOf'])
    with pytest.raises(ModelCallError) as caught:
        research_budget.enforce(snapshot['state'], LoopAction(action='focus_tools', summary='不能借此重新检索', arguments={'tools': ['web_search']}))
    assert caught.value.code == 'TASK_SYNTHESIS_REQUIRED'


# 验证路由保留指定模型、上下文配置及实测用量。
@pytest.mark.parametrize('context', [32768, 65536])
def test_q4_model_name_context_and_measured_tokens_survive_routing(monkeypatch, context):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), 'ollama_num_ctx', 16384)
    snapshot = synthetic_snapshot()
    snapshot['window'] = context
    snapshot['connection'] = replace(snapshot['connection'], model_name='qwen3.8:27b', context_window_tokens=context)
    # 核对实际模型请求采用指定模型及推理设置。
    def provider(request):
        body = json.loads(request.content)
        assert body['model'] == 'qwen3.8:27b' and body['think'] is False
        assert body['options']['num_ctx'] == context and body['options']['num_predict'] == 1536
        value = {'action': 'tool', 'summary': '保存当前章节', 'name': 'write_document_section',
                 'arguments': {'title': '章节', 'instructions': '按真实材料写作'}}
        packet = {'message': {'content': json.dumps(value)}, 'done': True, 'done_reason': 'stop',
                  'prompt_eval_count': 2718, 'eval_count': 128, 'eval_duration': 100000000}
        return httpx.Response(200, stream=ByteStream([(json.dumps(packet) + '\n').encode()]))
    mocked(monkeypatch, provider)
    value = asyncio.run(loop_model.decide(snapshot))
    assert value.name == 'write_document_section'
    metrics = safe_metrics(snapshot['model_metrics'])
    assert metrics['input_tokens'] == 2718 and metrics['output_tokens'] == 128
    assert metrics['requested_context'] == context and metrics['generation_ms'] == 100


# 验证原生结构化模式被拒绝后，回退请求恢复完整提示约束。
def test_native_schema_rejection_restores_complete_prompt_contract(monkeypatch):
    snapshot = synthetic_snapshot()
    calls = []
    # 记录原生及回退请求体，供测试比较两条路径使用的约束。
    def provider(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            assert '精确输出 JSON Schema' not in body['messages'][0]['content']
            return httpx.Response(422, json={'error': 'format structured output unsupported'})
        assert 'format' not in body and '精确输出 JSON Schema' in body['messages'][0]['content']
        from tests.test_autonomous_tasks import reply
        return reply({'action': 'tool', 'summary': '保存章节', 'name': 'write_document_section',
                      'arguments': {'title': '章节', 'instructions': '依据真实资料写作'}}, 'ollama')
    mocked(monkeypatch, provider)
    value = asyncio.run(loop_model.decide(snapshot))
    assert value.name == 'write_document_section' and len(calls) == 2


# 验证重复记录指标保持幂等，且不会导出原始字段。
def test_metrics_are_idempotent_and_never_export_raw_fields(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    metrics = {'input_tokens': 2000, 'output_tokens': 150, 'first_content_ms': 12,
               'raw_response': 'PRIVATE', 'input': 'PRIVATE', 'api_key': 'PRIVATE'}
    for _ in range(2):
        runs.record_model_metrics(job, metrics, 'coordinator', 'same-model-call')
    result = get(member, created['id'])
    events = [event for event in result['events'] if event['type'] == 'model_measured']
    assert len(events) == 1 and events[0]['metrics'] == safe_metrics(metrics)
    assert result['state']['runtime']['model_metrics']['coordinator']['input_tokens'] == 2000
    assert 'PRIVATE' not in json.dumps(result)
    assert safe_failure_details({'stage': [], 'exception_type': {'secret': 'PRIVATE'}, 'storage_code': []}) == {}


# 验证相关来源选择有上限，完整来源登记仍保留。
def test_relevant_source_selection_is_bounded_and_keeps_full_registry():
    entries = [{'title': f'Other method {index}', 'summary': 'unrelated information', 'url': f'https://example.org/{index}'} for index in range(20)]
    entries.append({'title': 'Graph retrieval evaluation', 'summary': 'graph experiments', 'url': 'https://example.org/target'})
    ranked = documents.ranked_sources(entries, 'Graph retrieval', 'Compare evaluation')
    refs = documents.fit_sources(ranked, lambda value: True, limit=8)
    assert refs['sources'][0]['url'] == 'https://example.org/target'
    assert refs['source_coverage']['available'] == 21 and refs['source_coverage']['omitted'] == 13
    assert len(entries) == 21 and len(refs['sources']) == 8


# 验证长运行在动作之间让出调度时仍遵守预算与租约。
def test_long_run_yields_between_actions_without_budget_or_lease_bypass(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine)
    before = get(member, created['id'])
    # 一旦切片边界触发额外模型请求就使测试失败。
    async def forbidden(snapshot):
        raise AssertionError('A slice boundary must not start another model call')
    monkeypatch.setattr(loop_model, 'decide', forbidden)
    asyncio.run(task_worker.execute(job, yield_at=monotonic() - 1))
    queued = get(member, created['id'])
    assert queued['status'] == 'queued' and queued['rounds'] == before['rounds']
    assert queued['state']['approved_version'] == before['state']['approved_version']
    assert queued['state']['runtime'].get('research') == before['state']['runtime'].get('research')
    assert queued['last_error_code'] is None and queued['actions'] == before['actions']
    with pytest.raises(ModelCallError) as stale:
        runs.snapshot(job)
    assert stale.value.code == 'TASK_LEASE_LOST'
    resumed = task_worker.claim(owner_engine, org_id=job['org_id'])
    assert resumed['lease_token'] != job['lease_token'] and not resumed['recovering'] and not resumed['exhausted']
    assert runs.snapshot(resumed)['rounds'] == before['rounds']


# 验证检查点行锁不会使有效授权被误判为服务不可用。
def test_checkpoint_row_lock_does_not_turn_valid_authorization_into_an_outage(environment, owner_engine):
    _, _, job = approved(environment, owner_engine)
    # 模拟合法发布事务同时占用两条进度记录。此时仍应能读取当前身份和撤权代次，
    # 租约行繁忙时可跳过一次续租。
    with Session(owner_engine) as db, db.begin(), ThreadPoolExecutor(max_workers=1) as pool:
        db.scalar(select(TaskRun).where(TaskRun.id == job['run_id']).with_for_update())
        locked_job = db.scalar(select(TaskJob).where(TaskJob.id == job['id']).with_for_update())
        before = locked_job.lease_until
        started = monotonic()
        pool.submit(task_worker.renew, job).result(3)
        assert monotonic() - started < 1
        assert locked_job.lease_until == before
    task_worker.renew(job)
    with Session(owner_engine) as db:
        assert db.get(TaskJob, job['id']).lease_until > before
