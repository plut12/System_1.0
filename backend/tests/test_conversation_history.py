"""历史会话以真实用户消息为准，覆盖草稿、分页、隔离和三种提交路径。"""
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from app.models.entities import Message
from tests.test_chat_runs import ask, configured, events, mocked
from tests.test_conversation_composer import conversation, upload
from tests.test_manuscript_agent import body


def history(client, **params):
    """读取实际历史接口，分页数据和总数必须使用相同筛选条件。"""
    result = client.get('/api/v1/conversations', params=params)
    assert result.status_code == 200, result.text
    return result.json()


def test_active_conversation_cannot_be_archived(environment, owner_engine):
    member = environment.client('one_member')
    ident = conversation(member)
    path = f'/api/v1/conversations/{ident}'
    message_id = uuid4()
    with Session(owner_engine) as db, db.begin():
        db.add(Message(id=message_id, org_id=environment.accounts['one_member'].org_id,
                       conversation_id=UUID(ident), role='assistant', content='', status='streaming'))
    blocked = member.delete(path)
    assert blocked.status_code == 409
    assert blocked.json()['error']['code'] == 'EXECUTION_ACTIVE'
    assert member.get(path).status_code == 200
    with Session(owner_engine) as db, db.begin():
        db.get(Message, message_id).status = 'cancelled'
    assert member.delete(path).status_code == 200
    assert member.post(path + '/restore').status_code == 200


# 验证空草稿、设置修改及非用户消息不会进入历史列表。
def test_empty_drafts_settings_and_non_user_messages_do_not_enter_history(environment, owner_engine):
    member = environment.client('one_member')
    drafts = [conversation(member), conversation(member, chat_mode='plan'), conversation(member, agent_key='manuscript')]
    for ident in drafts:
        path = f'/api/v1/conversations/{ident}'
        assert member.patch(path, json={'title': '已经填写标题但还未提问'}).status_code == 200
        assert member.get(path).status_code == 200
    assert member.patch(f'/api/v1/conversations/{drafts[0]}/mode', json={'chat_mode': 'plan'}).status_code == 200
    assert member.patch(f'/api/v1/conversations/{drafts[0]}/model', json={'model_config_id': None}).status_code == 200
    # 记忆重置提示或系统/工具消息不是用户提问，不能把空草稿变成历史。
    with Session(owner_engine) as db, db.begin():
        db.add_all([Message(org_id=environment.accounts['one_member'].org_id, conversation_id=UUID(drafts[0]),
                            role=role, content='仅系统辅助内容') for role in ('system', 'assistant', 'tool')])
    data = history(member)
    assert data['items'] == [] and data['total'] == 0
    assert member.get(f'/api/v1/conversations/{drafts[0]}/messages').json()['total'] == 3


# 验证用户消息分页无重复，且列表只包含当前所有者的数据。
def test_user_messages_paginate_without_duplicates_and_keep_private_ownership(environment):
    member = environment.client('one_member')
    for _ in range(5):
        conversation(member)
    visible = []
    for index in range(3):
        ident = conversation(member)
        for turn in range(index + 1):
            response = member.post(f'/api/v1/conversations/{ident}/messages', json={'content': f'项目问题 {index}-{turn}'})
            assert response.status_code == 201, response.text
        visible.append(ident)
    # 标题不是判断依据，即使仍叫“新会话”，实际已提交消息也必须出现。
    assert member.patch(f'/api/v1/conversations/{visible[0]}', json={'title': '新会话'}).status_code == 200
    for who in ('one_admin', 'two_member'):
        other = environment.client(who)
        ident = conversation(other)
        assert other.post(f'/api/v1/conversations/{ident}/messages', json={'content': '其他成员的私有问题'}).status_code == 201
        assert history(other)['total'] == 1
    all_rows = history(member)
    assert all_rows['total'] == 3 and {row['id'] for row in all_rows['items']} == set(visible)
    paged = [history(member, page=page, page_size=1) for page in range(1, 5)]
    assert all(data['total'] == 3 for data in paged)
    assert [data['items'][0]['id'] for data in paged[:3]] == [row['id'] for row in all_rows['items']]
    assert paged[-1]['items'] == []
    assert member.delete(f'/api/v1/conversations/{visible[1]}').status_code == 200
    assert history(member)['total'] == 2
    assert environment.client('one_auditor').get('/api/v1/conversations').status_code == 403


# 验证仅提交附件的用户消息也构成有效历史。
def test_attachment_only_user_message_is_valid_history(environment):
    member = environment.client('one_member')
    ident = conversation(member)
    file = upload(member)
    assert history(member)['total'] == 0
    result = member.post(f'/api/v1/conversations/{ident}/messages', json={'attachment_ids': [file['id']]})
    assert result.status_code == 201 and result.json()['content'] == ''
    assert history(member)['items'][0]['id'] == ident and history(member)['total'] == 1


# 验证问答、规划、专家会话从首次用户提交开始进入历史。
@pytest.mark.parametrize('kind', ['ask', 'plan', 'agent'])
def test_first_submission_enters_history_for_qa_plan_and_expert(environment, monkeypatch, kind):
    _, member, model, ident = configured(environment, 'api')
    if kind == 'plan':
        assert member.patch(f'/api/v1/conversations/{ident}/mode', json={'chat_mode': 'plan'}).status_code == 200
    elif kind == 'agent':
        ident = conversation(member, agent_key='manuscript')
    assert history(member)['total'] == 0
    if kind == 'ask':
        mocked(monkeypatch, lambda request: httpx.Response(200, content=(
            'data: {"choices":[{"delta":{"content":"先核对项目资料。"},"finish_reason":"stop"}]}\n\n'
            'data: [DONE]\n\n').encode()))
        assert events(ask(member, ident, '梳理项目下一步工作'))[-1]['type'] == 'completed'
    elif kind == 'plan':
        response = member.post(f'/api/v1/conversations/{ident}/task-runs', json={
            'content': '梳理项目下一步工作', 'client_request_id': str(uuid4())})
        assert response.status_code == 201, response.text
        assert member.post(f'/api/v1/task-runs/{response.json()["id"]}/cancel').status_code == 200
    else:
        response = member.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=ident))
        assert response.status_code == 201, response.text
        assert member.post(f'/api/v1/agents/runs/{response.json()["run_id"]}/cancel').status_code == 200
    data = history(member)
    assert data['total'] == 1 and [row['id'] for row in data['items']] == [ident]
    assert member.get(f'/api/v1/conversations/{ident}/messages').json()['total'] == 2
