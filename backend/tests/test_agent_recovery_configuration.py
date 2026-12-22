"""验证模型配置变更会阻止旧运行重新入队，并检查失败诊断和已保存的检查点。"""
import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.academic import WritingNodeRun
from app.models.agents import AgentEvent, AgentJob, AgentRun, AgentStep
from app.models.entities import Message, ModelConfig
from app.services.agent_runs import model_stamp
from app.workers.agent_worker import process_one
from tests.test_academic_writing import add_material, run, setup
from tests.test_chat_runs import configured, mocked
from tests.test_manuscript_agent import dispatcher as dispatcher_fixture
from tests.test_model_stream import ByteStream


# 复用调度夹具以便执行模型切换及失败恢复场景。
@pytest.fixture(name='dispatcher')
def academic_dispatcher():
    yield from dispatcher_fixture.__wrapped__()


# 验证切换模型创建新执行并保留旧失败记录与原因。
def test_model_change_explains_new_execution_and_preserves_failed_run(environment, owner_engine):
    admin, member, model, conversation = configured(environment)
    account = environment.accounts['one_member']
    ident, question_id = uuid4(), uuid4()
    counters = {'limit_kind': 'transport_bytes', 'limit': 100, 'received_bytes': 120, 'max_output_tokens': 8192}
    with Session(owner_engine) as db, db.begin():
        snapshot = model_stamp(db.get(ModelConfig, UUID(model['id'])))
        db.add(Message(id=question_id, org_id=account.org_id, conversation_id=UUID(conversation), role='user', content='原写作要求'))
        db.flush()
        db.add(Message(id=ident, org_id=account.org_id, conversation_id=UUID(conversation), role='assistant', content='', status='failed', reply_to_id=question_id))
        db.add(AgentRun(id=ident, org_id=account.org_id, owner_id=account.member_id, conversation_id=UUID(conversation),
            client_request_id=uuid4(), request_digest='fixture', model_config_id=UUID(model['id']), model_snapshot=snapshot,
            definition_snapshot={'name': '文稿生成'}, brief={'requirements': '原写作要求'}, title='隔离失败任务',
            status='failed', stage='drafting', last_error_code='MODEL_RESPONSE_TOO_LARGE'))
        db.flush()
        db.add(AgentJob(org_id=account.org_id, owner_id=account.member_id, run_id=ident, status='failed', attempts=1))
        db.add(AgentStep(org_id=account.org_id, owner_id=account.member_id, run_id=ident, name='drafting', position=1,
            status='failed', details={'failure': counters}))
    changed = admin.patch('/api/v1/model-configs/' + model['id'], json={'name': model['name'], 'model_type': 'chat',
        'provider': 'ollama', 'model_name': 'test-model', 'base_url': 'http://model.test', 'max_tokens': 4096})
    assert changed.status_code == 200
    result = member.get('/api/v1/agents/runs/' + str(ident)).json()
    assert result['error_code'] == 'MODEL_RESPONSE_TOO_LARGE'
    assert '大小上限' in result['error_message'] and result['error_diagnostics'] == counters
    assert result['can_retry'] is False and result['restart_required'] is True
    assert result['retry_blocked_code'] == 'AGENT_MODEL_CHANGED' and result['retry_blocked_reason']
    response = member.post('/api/v1/agents/runs/' + str(ident) + '/retry')
    assert response.status_code == 409 and response.json()['error']['code'] == 'AGENT_MODEL_CHANGED'
    with Session(owner_engine) as db:
        run = db.get(AgentRun, ident)
        job = db.scalar(select(AgentJob).where(AgentJob.run_id == ident))
        assert run.status == 'failed' and run.model_snapshot == snapshot and run.event_sequence == 0
        assert job.status == 'failed' and job.attempts == 1
        assert db.scalar(select(AgentEvent).where(AgentEvent.run_id == ident)) is None


# 验证工作进程保留已完成的检查点，且只公开受限的诊断字段。
def test_academic_worker_preserves_checkpoints_and_public_limit_diagnostics(environment, owner_engine, dispatcher, monkeypatch):
    _, member, model, project, _ = setup(environment, owner_engine, protocol='api')
    project = add_material(member, project)
    monkeypatch.setattr(get_settings(), 'model_stream_max_bytes', 120)
    upstream = ByteStream([b': heartbeat\n\n'] * 20)
    calls = []
    # 记录模型调用并返回可控流，以核对失败后的诊断与重试次数。
    def provider(request):
        calls.append(request)
        return httpx.Response(200, stream=upstream)
    mocked(monkeypatch, provider)
    item, _ = run(member, project, model, 'prepare')
    assert asyncio.run(process_one(dispatcher))
    result = member.get('/api/v1/agents/runs/' + item['run_id']).json()
    assert result['status'] == 'failed' and result['error_code'] == 'MODEL_STREAM_TOTAL_TOO_LARGE'
    assert '累计传输量' in result['error_message'] and result['error_diagnostics']['received_bytes'] > 120
    assert result['error_diagnostics']['max_output_tokens'] == min(8192, model['max_tokens'])
    assert len(calls) == 1 and upstream.closed
    with Session(owner_engine) as db:
        saved = list(db.scalars(select(WritingNodeRun).where(WritingNodeRun.run_id == UUID(item['run_id']))))
        assert len(saved) == 1 and saved[0].node_key == 'materials'
        step = db.scalar(select(AgentStep).where(AgentStep.run_id == UUID(item['run_id']), AgentStep.status == 'failed'))
        assert step.details['failure']['limit_kind'] == 'transport_bytes'
        assert step.details['history'][-1]['phase'] == 'response_limit_exceeded'
