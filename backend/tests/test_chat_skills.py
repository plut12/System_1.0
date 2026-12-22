"""验证选中的技能进入本轮模型上下文，并检查移除、版本变化和组织隔离。"""
import json
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.catalog import Skill
from app.models.entities import AuditLog, Conversation, Membership, Message, RolePermission
from tests.test_chat_runs import ask, configured, events, mocked
from tests.test_definition_catalog import definitions, patch
from tests.test_model_stream import ByteStream


# 通过服务端接口保存技能 ID 和版本，后续断言使用实际会话选择。
def bind(member, conversation, skill):
    response = member.patch(f'/api/v1/conversations/{conversation}/skill',
        json={'skill_id': skill['id'], 'skill_version': skill['version']})
    assert response.status_code == 200, response.text
    return response.json()


# 提供可控模型协议结果以检查请求内容、流完成和持久状态。
def provider(monkeypatch, bodies, protocol='ollama'):
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。
    def handler(request):
        bodies.append(json.loads(request.content))
        if protocol == 'api':
            raw = 'data: ' + json.dumps({'choices': [{'delta': {'content': '这是按技能完成的结果。'}}]}, ensure_ascii=False) + '\n\ndata: [DONE]\n\n'
        else:
            raw = json.dumps({'message': {'content': '这是按技能完成的结果。'}, 'done': False}, ensure_ascii=False) + '\n{"message":{"content":""},"done":true}\n'
        return httpx.Response(200, stream=ByteStream([raw.encode()]))
    mocked(monkeypatch, handler)


# 验证所选技能指令进入真实模型上下文，但内部完整快照不出现在公共接口。
@pytest.mark.parametrize('protocol', ['api', 'ollama'])
@pytest.mark.parametrize('stage,phrase', [('planning', '只规划提纲'), ('drafting', '不只给写作建议'), ('reviewing', '完整修订稿')])
def test_selected_skill_is_in_model_context_and_private_snapshot_is_not_exposed(environment, owner_engine, monkeypatch, protocol, stage, phrase):
    admin, member, _, conv = configured(environment, protocol)
    skill = next(item for item in definitions(admin, 'skills') if item['stage'] == stage)
    bind(member, conv, skill)
    assert member.get('/api/v1/conversations/' + conv).json()['selected_skill']['id'] == skill['id']
    calls = []; provider(monkeypatch, calls, protocol)
    result = events(ask(member, conv, '请按此技能处理我提供的材料', skill_id=skill['id'], skill_version=skill['version']))
    assert calls[0]['messages'][0]['role'] == 'system'
    assert skill['instructions'] in calls[0]['messages'][0]['content']
    assert phrase in calls[0]['messages'][0]['content']
    assert calls[0]['messages'][-1] == {'role': 'user', 'content': '请按此技能处理我提供的材料'}
    assert result[0]['skill']['version'] == skill['version']
    assert any(item['type'] == 'status' and item.get('phase') == 'skill' for item in result)
    assert result[-1]['type'] == 'completed'
    row = result[-1]['message']
    assert row['run']['skill']['id'] == skill['id'] and len(row['run']['skill']['sha256']) == 64
    assert result[0]['user_message']['run']['skill'] == row['run']['skill']
    market = member.get('/api/v1/skills/market/recommended').json()['items']
    assert next(item for item in market if item['id'] == skill['id'])['use_count'] == 1
    history = member.get(f'/api/v1/conversations/{conv}/messages').json()
    assert '_skill_snapshot' not in json.dumps([result, history])
    assert skill['instructions'] not in json.dumps([result, history], ensure_ascii=False)
    with Session(owner_engine) as db:
        saved = db.get(Message, UUID(row['id']))
        assert saved.run_details['_skill_snapshot']['instructions'].startswith(skill['instructions'])
        audits = list(db.scalars(select(AuditLog.details).where(AuditLog.resource_id == row['id'])))
        assert skill['instructions'] not in json.dumps(audits, ensure_ascii=False)


# 验证移除技能恢复普通问答，旧版本请求在定义变化后必须重新确认。
def test_remove_skill_restores_normal_chat_and_new_version_requires_confirmation(environment, owner_engine, monkeypatch):
    admin, member, _, conv = configured(environment)
    skill = next(item for item in definitions(admin, 'skills') if item['stage'] == 'planning')
    skill = patch(admin, 'skills', skill, instructions='旧版规划方法：先写明确目标，再列出可执行步骤。')
    bind(member, conv, skill)
    calls = []; provider(monkeypatch, calls)
    first = events(ask(member, conv, skill_id=skill['id'], skill_version=skill['version']))[-1]['message']
    updated = patch(admin, 'skills', skill, instructions='新版规划方法：先说明任务边界，再检查所需资料。')
    total = member.get(f'/api/v1/conversations/{conv}/messages').json()['total']
    rejected = ask(member, conv, skill_id=skill['id'], skill_version=skill['version'])
    assert rejected.status_code == 409 and rejected.json()['error']['code'] == 'SKILL_VERSION_CHANGED'
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == total
    assert member.get(f'/api/v1/conversations/{conv}').json()['selected_skill']['version'] == updated['version']
    events(ask(member, conv, skill_id=skill['id'], skill_version=updated['version']))
    assert updated['instructions'] in calls[-1]['messages'][0]['content']
    with Session(owner_engine) as db:
        assert skill['instructions'] in db.get(Message, UUID(first['id'])).run_details['_skill_snapshot']['instructions']
    assert member.patch(f'/api/v1/conversations/{conv}/skill', json={'skill_id': None}).status_code == 200
    assert member.get(f'/api/v1/conversations/{conv}').json()['selected_skill'] is None
    events(ask(member, conv, '普通问题', skill_id=None))
    assert not any('Skill：' in item['content'] for item in calls[-1]['messages'])


# 验证会话技能不能跨组织绑定，也不能同时绑定 Agent 和 Skill。
def test_database_rejects_cross_org_skill_and_dual_execution_mode(environment, owner_engine):
    admin, _, _, conv = configured(environment)
    own = definitions(admin, 'skills')[0]
    other = environment.client('two_admin').get('/api/v1/admin/skills').json()['items'][0]
    with pytest.raises(IntegrityError), Session(owner_engine) as db, db.begin():
        db.get(Conversation, UUID(conv)).skill_id = UUID(other['id'])
        db.flush()
    with pytest.raises(IntegrityError), Session(owner_engine) as db, db.begin():
        row = db.get(Conversation, UUID(conv))
        row.skill_id, row.agent_key = UUID(own['id']), 'manuscript'
        db.flush()


# 验证技能组织范围、隐藏、停用和声明权限分别影响目录及执行。
def test_skill_scope_hidden_disabled_and_declared_permissions(environment):
    admin, member, _, conv = configured(environment)
    skill = definitions(admin, 'skills')[0]
    other = environment.client('two_admin').get('/api/v1/admin/skills').json()['items'][0]
    assert member.patch(f'/api/v1/conversations/{conv}/skill', json={'skill_id': other['id']}).status_code == 404
    assert member.post('/api/v1/conversations', json={'skill_id': other['id']}).status_code == 404
    assert admin.patch(f'/api/v1/conversations/{conv}/skill', json={'skill_id': skill['id']}).status_code == 404
    bind(member, conv, skill)
    skill = patch(admin, 'skills', skill, is_visible=False)
    assert member.post('/api/v1/conversations', json={'skill_id': skill['id']}).status_code == 404
    assert not any(item['id'] == skill['id'] for item in member.get('/api/v1/conversations/options').json()['skills'])
    assert member.get('/api/v1/conversations/' + conv).json()['selected_skill']['chat_available']
    skill = patch(admin, 'skills', skill, is_enabled=False)
    assert ask(member, conv).status_code == 409
    assert member.get('/api/v1/conversations/' + conv).json()['selected_skill']['chat_available'] is False
    skill = patch(admin, 'skills', skill, is_enabled=True, is_visible=True, required_permissions=['system:read'])
    assert member.patch(f'/api/v1/conversations/{conv}/skill', json={'skill_id': skill['id']}).status_code == 403
    assert ask(member, conv).status_code == 403
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 0


# 验证带工具或结构化契约的技能不能被普通聊天静默执行。
@pytest.mark.parametrize('declaration', [{'tool_names': ['shell']}, {'input_schema': {'type': 'object'}}, {'output_schema': {'type': 'object'}}])
def test_unsupported_tool_or_schema_skills_are_not_silently_executed(environment, declaration):
    admin, member, _, conv = configured(environment)
    skill = admin.post('/api/v1/admin/skills', json={'key': 'schema-skill', 'name': '专用技能', 'stage': 'custom',
        'instructions': '按约定输入输出执行。', 'is_enabled': True, **declaration}).json()
    option = next(item for item in member.get('/api/v1/skills').json() if item['id'] == skill['id'])
    assert not option['chat_available'] and option['chat_unavailable_reason']
    assert member.patch(f'/api/v1/conversations/{conv}/skill', json={'skill_id': skill['id']}).status_code == 409


# 验证过大的技能前缀在写入前被拒绝，专家流程保持独立。
def test_skill_budget_rejects_before_message_creation_and_agent_mode_is_exclusive(environment):
    admin, member, _, conv = configured(environment)
    skill = admin.post('/api/v1/admin/skills', json={'key': 'large-skill', 'name': '大指令技能', 'stage': 'custom',
        'instructions': '文' * 12000, 'is_enabled': True}).json()
    bind(member, conv, skill)
    result = ask(member, conv, '需要按技能执行的任务')
    assert result.status_code == 422 and result.json()['error']['code'] == 'SKILL_CONTEXT_TOO_LARGE'
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 0
    assert member.post('/api/v1/conversations', json={'agent_key': 'manuscript', 'skill_id': skill['id']}).status_code == 422
    agent = member.post('/api/v1/conversations', json={'agent_key': 'manuscript'}).json()
    assert member.patch(f'/api/v1/conversations/{agent["id"]}/skill', json={'skill_id': skill['id']}).status_code == 409


# 验证撤销技能权限后禁止继续执行，但仍允许成员移除失效选择。
def test_revoked_skill_permission_blocks_execution_but_allows_removal(environment, owner_engine):
    admin, member, _, conv = configured(environment)
    skill = definitions(admin, 'skills')[0]
    bind(member, conv, skill)
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        db.execute(delete(RolePermission).where(RolePermission.org_id == account.org_id,
            RolePermission.role_id == account.role_id, RolePermission.permission_code == 'skills:use'))
        db.get(Membership, account.member_id).authz_version += 1
    assert ask(member, conv).status_code == 403
    assert member.get('/api/v1/conversations/options').json()['skills'] == []
    assert member.patch(f'/api/v1/conversations/{conv}/skill', json={'skill_id': None}).status_code == 200
