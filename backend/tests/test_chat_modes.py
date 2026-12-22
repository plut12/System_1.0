"""验证会话模式能保存并传递到模型请求，且每次运行保留当时的模式快照。"""
import json
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.entities import Conversation, Message
from app.services import chat_modes
from tests.test_chat_runs import ask, configured, events
from tests.test_chat_skills import provider
from tests.test_definition_catalog import definitions


# 通过真实菜单选择 Ask/Plan，等待已保存的当前模式显示后再继续。
def choose(member, conv, mode):
    result = member.patch(f'/api/v1/conversations/{conv}/mode', json={'chat_mode': mode})
    assert result.status_code == 200, result.text
    return result.json()


# 验证Ask/Plan 实际进入上游请求，切换和重生成不改写旧回答模式快照。
@pytest.mark.parametrize('protocol', ['api', 'ollama'])
def test_mode_reaches_provider_and_each_run_retains_its_snapshot(environment, owner_engine, monkeypatch, protocol):
    _, member, _, conv = configured(environment, protocol)
    assert member.get(f'/api/v1/conversations/{conv}').json()['chat_mode'] == 'ask'
    calls = []; provider(monkeypatch, calls, protocol)
    first = events(ask(member, conv, '解释项目验收', chat_mode='ask'))
    assert first[0]['mode']['key'] == 'ask'
    assert chat_modes.POLICIES['ask']['instructions'] in calls[-1]['messages'][0]['content']
    assert 'tools' not in calls[-1] and 'functions' not in calls[-1]
    assert choose(member, conv, 'plan')['chat_mode'] == 'plan'
    assert next(row for row in member.get('/api/v1/conversations').json()['items'] if row['id'] == conv)['chat_mode'] == 'plan'
    plan = events(ask(member, conv, '制定验收方案', chat_mode='plan'))
    assert plan[0]['mode']['key'] == plan[-1]['message']['run']['mode']['key'] == 'plan'
    assert chat_modes.POLICIES['plan']['instructions'] in calls[-1]['messages'][0]['content']
    assert not any(chat_modes.POLICIES['ask']['instructions'] in row['content'] for row in calls[-1]['messages'])
    assert calls[-1]['messages'][-1] == {'role': 'user', 'content': '制定验收方案'}
    user_id = plan[0]['user_message']['id']
    choose(member, conv, 'ask')
    retry = events(ask(member, conv, '', user_message_id=user_id, chat_mode='ask'))
    assert retry[-1]['message']['run']['mode']['key'] == 'ask'
    rows = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert [row['run']['mode']['key'] for row in rows if row['role'] == 'assistant'] == ['ask', 'plan', 'ask']
    assert '_mode_snapshot' not in json.dumps([first, plan, retry, rows])
    with Session(owner_engine) as db:
        saved = db.get(Message, UUID(plan[-1]['message']['id']))
        assert saved.run_details['_mode_snapshot'] == chat_modes.freeze('plan')


# 验证规划约束位于 Skill 指令之后，组合使用仍保留选择且不开放执行工具。
def test_plan_applies_after_skill_without_executing_or_losing_selection(environment, monkeypatch):
    admin, member, _, _ = configured(environment)
    skill = next(row for row in definitions(admin, 'skills') if row['stage'] == 'drafting')
    created = member.post('/api/v1/conversations', json={'chat_mode': 'plan', 'skill_id': skill['id']})
    assert created.status_code == 201
    conv = created.json()['id']
    calls = []; provider(monkeypatch, calls)
    result = events(ask(member, conv, '规划一份项目汇报', chat_mode='plan', skill_id=skill['id']))
    systems = [row['content'] for row in calls[-1]['messages'] if row['role'] == 'system']
    assert skill['instructions'] in systems[0]
    assert chat_modes.POLICIES['plan']['instructions'] in systems[-1]
    assert '模式约束优先于 Skill 工作方法' in systems[-1]
    assert result[-1]['message']['run']['mode']['key'] == 'plan'
    assert result[-1]['message']['run']['skill']['id'] == skill['id']
    choose(member, conv, 'ask')
    assert member.get(f'/api/v1/conversations/{conv}').json()['skill_id'] == skill['id']


# 验证模式值、会话归属、生成中切换及旧页面提交均经过校验。
def test_mode_validation_permissions_busy_and_stale_submit(environment, owner_engine):
    admin, member, _, conv = configured(environment)
    path = f'/api/v1/conversations/{conv}/mode'
    for client, status in [(admin, 404), (environment.client('two_member'), 404), (environment.client('one_auditor'), 403)]:
        assert client.patch(path, json={'chat_mode': 'plan'}).status_code == status
    for invalid in ['craft', '', None]:
        assert member.patch(path, json={'chat_mode': invalid}).status_code == 422
        assert member.post('/api/v1/conversations', json={'chat_mode': invalid}).status_code == 422
    choose(member, conv, 'plan')
    rejected = ask(member, conv, chat_mode='ask')
    assert rejected.status_code == 409 and rejected.json()['error']['code'] == 'CHAT_MODE_CHANGED'
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 0
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        item = Message(org_id=account.org_id, conversation_id=UUID(conv), role='assistant', content='',
                       status='streaming', created_at=datetime.now(UTC))
        db.add(item); db.flush(); ident = item.id
    rejected = member.patch(path, json={'chat_mode': 'ask'})
    assert rejected.status_code == 409 and rejected.json()['error']['code'] == 'CHAT_RUNNING'
    with Session(owner_engine) as db, db.begin():
        db.get(Message, ident).status = 'cancelled'
    choose(member, conv, 'ask')
    assert member.delete(f'/api/v1/conversations/{conv}').status_code == 200
    assert member.patch(path, json={'chat_mode': 'plan'}).status_code == 404


# 验证数据库拒绝非法模式，以及专家绑定与普通规划模式共存。
def test_database_constraints_and_agent_flow_exclusion(environment, owner_engine):
    _, member, _, conv = configured(environment)
    assert member.post('/api/v1/conversations', json={'agent_key': 'manuscript', 'chat_mode': 'plan'}).status_code == 422
    agent = member.post('/api/v1/conversations', json={'agent_key': 'manuscript'}).json()
    assert member.patch(f'/api/v1/conversations/{agent["id"]}/mode', json={'chat_mode': 'plan'}).status_code == 409
    for ident, mode in [(conv, 'invalid'), (agent['id'], 'plan')]:
        with pytest.raises(IntegrityError), Session(owner_engine) as db, db.begin():
            db.get(Conversation, UUID(ident)).chat_mode = mode
            db.flush()


# 验证模式在请求并发窗口内变化时，锁后复核拒绝创建错误模式的消息。
def test_concurrent_mode_switch_is_rechecked_before_message_creation(environment, owner_engine, monkeypatch):
    _, member, _, conv = configured(environment)
    from app.api import chat
    acquire = chat.acquire_run

    # 在租约获取前制造会话模式变化，精确覆盖锁前与锁后检查之间的竞争窗口。 覆盖约束：模式在请求并发窗口内变化时，锁后复核拒绝创建错误模式的消息。
    def change_then_acquire(*args):
        with Session(owner_engine) as db, db.begin():
            db.get(Conversation, UUID(conv)).chat_mode = 'plan'
        return acquire(*args)

    monkeypatch.setattr(chat, 'acquire_run', change_then_acquire)
    result = ask(member, conv, chat_mode='ask')
    assert result.status_code == 409 and result.json()['error']['code'] == 'CHAT_MODE_CHANGED'
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 0
