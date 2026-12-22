"""验证专家目录、个人会话绑定、多轮执行记录以及取消和重试后的状态。"""
import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.agents import AgentJob
from tests.test_chat_runs import configured
from tests.test_manuscript_agent import SAMPLE, body, dispatcher, provider
from app.workers.agent_worker import process_one


# 通过真实创建接口绑定专家会话，不把目录读取当作召唤成功。
def summon(member):
    response = member.post('/api/v1/conversations', json={'agent_key': 'manuscript', 'title': '新会话'})
    assert response.status_code == 201, response.text
    return response.json()['id']


# 验证专家目录、召唤绑定、运行及刷新恢复形成真实闭环。
def test_agent_catalog_and_conversation_roundtrip(environment, dispatcher, monkeypatch):
    admin, member, model, _ = configured(environment)
    catalog = member.get('/api/v1/agents/catalog').json()['items']
    assert [a['key'] for a in catalog] == ['manuscript']
    assert len(catalog[0]['examples']) == 3 and len(catalog[0]['steps']) == 4
    conv = summon(member)
    request = body(model, conversation_id=conv)
    first = member.post('/api/v1/agents/manuscript/runs', json=request)
    assert first.status_code == 201, first.text
    run = first.json()
    assert member.post('/api/v1/agents/manuscript/runs', json=request).json()['run_id'] == run['run_id']
    rows = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert len(rows) == 2 and rows[0]['content'] == request['requirements']
    assert rows[1]['id'] == run['run_id'] and rows[1]['status'] == 'streaming'
    assert rows[1]['reply_to_id'] == rows[0]['id']
    assert rows[1]['run']['agent_key'] == 'manuscript'
    assert member.get(f'/api/v1/conversations/{conv}').json()['agent_key'] == 'manuscript'
    bypass = member.post(f'/api/v1/conversations/{conv}/runs', json={'content': '绕过流程', 'client_request_id': str(uuid4())})
    assert bypass.status_code == 409 and bypass.json()['error']['code'] == 'AGENT_CONVERSATION'
    bodies = []; provider(monkeypatch, bodies)
    assert asyncio.run(process_one(dispatcher))
    rows = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert rows[1]['status'] == 'complete' and '当前进展' in rows[1]['content']
    history = member.get(f'/api/v1/agents/runs?conversation_id={conv}').json()['items']
    assert len(history) == 1 and history[0]['conversation_id'] == conv
    assert len(history[0]['artifacts']) == 2 and len(history[0]['steps']) == 4
    assert history[0]['message_id'] == run['run_id'] and history[0]['feedback'] is None
    assert member.patch(f'/api/v1/conversations/{conv}/messages/{run["run_id"]}/feedback', json={'feedback': 'like'}).status_code == 200
    assert member.get('/api/v1/agents/runs/' + run['run_id']).json()['feedback'] == 'like'
    events = member.get(f'/api/v1/agents/runs/{run["run_id"]}/events').text
    values = [json.loads(line[6:]) for line in events.splitlines() if line.startswith('data: ')]
    assert any(e['data'].get('received_characters', 0) > 0 for e in values)
    second = member.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=conv, requirements='压缩为简短总结，保留后续安排。')).json()
    assert second['run_id'] != run['run_id'] and asyncio.run(process_one(dispatcher))
    assert len(bodies) == 6
    assert '上一轮终稿' in bodies[3]['messages'][1]['content']
    assert '压缩为简短总结' in bodies[3]['messages'][1]['content']
    result = member.get('/api/v1/agents/runs/' + second['run_id']).json()
    assert '上一轮终稿' not in result['brief']['reference_text']
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 4


# 验证专家会话归成员私有，普通问答不能绕过绑定进入专家执行。
@pytest.mark.parametrize('who', ['one_admin', 'two_member'])
def test_agent_conversation_private_and_normal_chat_not_bound(environment, who):
    _, member, model, normal = configured(environment)
    conv = summon(member)
    stranger = environment.client(who)
    assert stranger.get(f'/api/v1/agents/runs?conversation_id={conv}').status_code == 404
    assert stranger.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=conv)).status_code == 404
    assert member.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=normal)).status_code == 404
    assert member.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=conv, owner_id=str(uuid4()))).status_code == 422
    auditor = environment.client('one_auditor')
    assert auditor.get('/api/v1/agents/catalog').status_code == 403
    assert auditor.post('/api/v1/conversations', json={'agent_key': 'manuscript'}).status_code == 403


# 验证专家取消、失败与检查点重试都同步到正确会话消息。
def test_agent_conversation_cancel_retry_and_failure_messages(environment, owner_engine, dispatcher, monkeypatch):
    _, member, model, _ = configured(environment)
    conv = summon(member)
    run = member.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=conv)).json()
    ident = run['run_id']
    assert member.post(f'/api/v1/agents/runs/{ident}/cancel').json()['status'] == 'cancelled'
    with Session(owner_engine) as db:
        assert db.scalar(select(AgentJob.status).where(AgentJob.run_id == ident)) == 'cancelled'
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['items'][1]['status'] == 'cancelled'
    assert member.post(f'/api/v1/agents/runs/{ident}/retry').json()['status'] == 'queued'
    bodies = []; provider(monkeypatch, bodies, invalid_review=True)
    assert asyncio.run(process_one(dispatcher))
    rows = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert len(rows) == 2 and rows[1]['status'] == 'failed' and '当前进展' in rows[1]['content']
    assert member.post(f'/api/v1/agents/runs/{ident}/retry').status_code == 200
    provider(monkeypatch, bodies)
    assert asyncio.run(process_one(dispatcher))
    assert len(bodies) == 5  # 先给一次有限纠错机会，再显式恢复审阅，规划和起草结果继续复用。
    rows = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert len(rows) == 2 and rows[1]['status'] == 'complete'
