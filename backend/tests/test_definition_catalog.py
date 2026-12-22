# 验证专家和技能定义的管理权限、初始数据幂等性、可见性及修订审计。
import asyncio
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.models.catalog import Agent, AgentSkill, Skill
from app.models.agents import AgentRun
from app.models.entities import AuditLog, Membership, MembershipRole, Role, RolePermission
from app.services.definition_catalog import seed_definitions
from tests.test_chat_runs import configured
from tests.test_manuscript_agent import body, dispatcher, provider
from app.workers.agent_worker import process_one


# 读取当前组织定义管理列表，后续变更使用服务端实际 ID 和版本。
def definitions(client, kind):
    response = client.get('/api/v1/admin/' + kind)
    assert response.status_code == 200, response.text
    return response.json()['items']


# 携带已有修订号更新定义，覆盖真实版本冲突及权限路径。
def patch(client, kind, row, **values):
    response = client.patch(f'/api/v1/admin/{kind}/{row["id"]}', json={'expected_version': row['version'], **values})
    assert response.status_code == 200, response.text
    return response.json()


# 建立指向已注册执行器的测试专家，关联本组织测试技能。
def custom_agent(admin, **extra):
    return admin.post('/api/v1/admin/agents', json={'key': 'project-summary', 'name': '项目总结助手', 'is_enabled': True,
        'instructions': 'Agent固定写作指导', 'skill_ids': [s['id'] for s in definitions(admin, 'skills')], **extra})


# 验证仅委派管理权限不能越过内置管理员身份要求。
def test_management_admin_only_even_delegated_permission(environment, owner_engine):
    admin, member, _, _ = configured(environment)
    assert admin.get('/api/v1/auth/me').json()['is_system_admin']
    assert not member.get('/api/v1/auth/me').json()['is_system_admin']
    agent = definitions(admin, 'agents')[0]
    for name in ['one_member', 'one_auditor', 'two_member']:
        client = environment.client(name)
        for kind in ['agents', 'skills']:
            assert client.get('/api/v1/admin/' + kind).status_code == 403
            assert client.post('/api/v1/admin/' + kind, json={'key':'new-definition','name':'不可创建'}).status_code == 403
            assert client.patch(f'/api/v1/admin/{kind}/{agent["id"]}', json={'expected_version': 1, 'is_visible': False}).status_code == 403
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        role = Role(org_id=account.org_id, code='delegated-manager', name='委派管理权限', is_builtin=False)
        db.add(role); db.flush()
        db.add_all([RolePermission(org_id=account.org_id, role_id=role.id, permission_code=p) for p in ['agents:manage','skills:manage']])
        db.add(MembershipRole(org_id=account.org_id,membership_id=account.member_id,role_id=role.id))
        db.get(Membership, account.member_id).authz_version += 1
    assert member.get('/api/v1/admin/agents').status_code == 403
    assert member.get('/api/v1/admin/skills').status_code == 403
    assert not member.get('/api/v1/auth/me').json()['is_system_admin']


# 验证目录显示开关、幂等初始化、定义修订和审计保持一致。
def test_visibility_seed_idempotence_versions_and_audit(environment, owner_engine):
    admin, member, _, _ = configured(environment)
    agent = definitions(admin, 'agents')[0]
    agent = patch(admin,'agents',agent,is_visible=False,name='组织文稿助手')
    assert member.get('/api/v1/agents/catalog').json()['items'] == []
    assert definitions(admin,'agents')[0]['is_visible'] is False
    stale = admin.patch('/api/v1/admin/agents/'+agent['id'],json={'expected_version':1,'is_visible':True})
    assert stale.status_code == 409
    skill = definitions(admin,'skills')[0]
    skill = patch(admin,'skills',skill,is_visible=False)
    assert len(member.get('/api/v1/skills').json()) == 2
    with Session(owner_engine) as db,db.begin(): seed_definitions(db,environment.accounts['one_admin'].org_id)
    assert definitions(admin,'agents')[0]['name'] == '组织文稿助手'
    assert definitions(admin,'agents')[0]['is_visible'] is False
    assert len(definitions(admin,'skills')) == 3
    agent = patch(admin,'agents',agent,is_visible=True,instructions='不进入审计日志的私人编辑指令')
    assert member.get('/api/v1/agents/catalog').json()['items'][0]['name'] == '组织文稿助手'
    assert agent['version'] == 3
    with Session(owner_engine) as db:
        logs = list(db.scalars(select(AuditLog.details).where(AuditLog.org_id==environment.accounts['one_admin'].org_id)))
        assert '不进入审计日志' not in json.dumps(logs,ensure_ascii=False)


# 验证自定义专家和技能进入真实快照，隐藏与停用是不同控制。
def test_custom_agent_and_skill_real_snapshot_hidden_still_runs(environment, owner_engine, dispatcher, monkeypatch):
    admin, member, model, _ = configured(environment)
    skills = definitions(admin,'skills'); plan = next(s for s in skills if s['stage']=='planning')
    copied = admin.post('/api/v1/admin/skills',json={'key':'custom-plan','name':'项目总结规划','stage':'planning','instructions':'Skill旧版本指令','is_enabled':True}).json()
    response = custom_agent(admin,skill_ids=[copied['id'] if s['id']==plan['id'] else s['id'] for s in skills])
    assert response.status_code==201,response.text
    agent=response.json()
    conv=member.post('/api/v1/conversations',json={'agent_key':agent['key']}).json()['id']
    result=member.post('/api/v1/agents/manuscript/runs',json=body(model,conversation_id=conv))
    assert result.status_code==201,result.text
    run=result.json()
    copied=patch(admin,'skills',copied,instructions='Skill新版本指令',is_visible=False)
    agent=patch(admin,'agents',agent,is_visible=False,instructions='Agent新版本指令')
    assert all(a['key']!=agent['key'] for a in member.get('/api/v1/agents/catalog').json()['items'])
    calls=[];provider(monkeypatch,calls)
    assert asyncio.run(process_one(dispatcher))
    assert 'Skill旧版本指令' in calls[0]['messages'][0]['content']
    assert 'Skill新版本指令' not in calls[0]['messages'][0]['content']
    assert 'Agent固定写作指导' in calls[0]['messages'][0]['content']
    assert member.get('/api/v1/agents/runs/'+run['run_id']).json()['status']=='completed'
    # 隐藏定义仍可服务已绑定的会话，下一轮使用新的修订版本。
    second=member.post('/api/v1/agents/manuscript/runs',json=body(model,conversation_id=conv)).json()
    assert asyncio.run(process_one(dispatcher))
    assert 'Skill新版本指令' in calls[3]['messages'][0]['content'] and 'Agent新版本指令' in calls[3]['messages'][0]['content']
    with Session(owner_engine) as db:
        saved=db.get(AgentRun,UUID(run['run_id']))
        assert saved.agent_id==UUID(agent['id']) and saved.definition_snapshot['skills'][0]['version']>=1
    assert second['agent_id']==agent['id']


# 验证停用关联技能阻止后续运行，单纯修改显示不取消执行授权。
def test_disabling_skill_blocks_runs_but_not_visibility_changes(environment, dispatcher, monkeypatch):
    admin,member,model,_=configured(environment)
    agent=definitions(admin,'agents')[0]; skill=definitions(admin,'skills')[0]
    run=member.post('/api/v1/agents/manuscript/runs',json=body(model)).json()
    skill=patch(admin,'skills',skill,is_enabled=False)
    agent=patch(admin,'agents',agent,is_visible=False)
    calls=[];provider(monkeypatch,calls)
    assert asyncio.run(process_one(dispatcher))
    result=member.get('/api/v1/agents/runs/'+run['run_id']).json()
    assert result['status']=='failed' and result['error_code']=='AGENT_SKILL_DISABLED' and not calls
    assert member.post('/api/v1/agents/runs/'+run['run_id']+'/retry').status_code==409
    assert member.post('/api/v1/agents/manuscript/runs',json=body(model)).status_code==409
    skill=patch(admin,'skills',skill,is_enabled=True)
    agent=patch(admin,'agents',agent,is_enabled=False)
    assert member.post('/api/v1/conversations',json={'agent_key':'manuscript'}).status_code==409
    assert admin.delete('/api/v1/admin/agents/'+agent['id'],params={'expected_version':agent['version']}).status_code==409


# 验证定义管理组织隔离、组合外键、RLS 和输入边界均生效。
def test_organization_scope_fk_rls_and_payload_boundaries(environment, owner_engine):
    admin,member,_,_=configured(environment);other=environment.client('two_admin')
    agent=definitions(admin,'agents')[0];foreign=definitions(other,'skills')[0]
    assert other.get('/api/v1/admin/agents/'+agent['id']).status_code==404
    assert custom_agent(admin,skill_ids=[foreign['id']]).status_code==404
    for injected in ['org_id','created_by','is_builtin','version']:
        assert admin.post('/api/v1/admin/skills',json={'key':'invalid-new','name':'错误输入',injected:str(uuid4())}).status_code==422
    assert custom_agent(admin,executor_key='os.system').status_code==422
    assert admin.patch('/api/v1/admin/agents/'+agent['id'],json={'expected_version':agent['version'],'instructions':'bad\x00text'}).status_code==422
    account=environment.accounts['one_member']
    with SessionFactory.begin() as db:
        set_memory_scope(db,account.org_id,account.member_id)
        assert db.execute(update(Agent).where(Agent.id==agent['id']).values(is_visible=False)).rowcount==0
    with pytest.raises(DBAPIError):
        with SessionFactory.begin() as db:
            set_memory_scope(db,account.org_id,account.member_id)
            db.add(Skill(org_id=account.org_id,key='sql-injected',name='不允许',stage='custom'));db.flush()
    admin_account=environment.accounts['one_admin']
    with pytest.raises(DBAPIError):
        with SessionFactory.begin() as db:
            set_memory_scope(db,admin_account.org_id,admin_account.member_id)
            db.add(AgentSkill(org_id=admin_account.org_id,agent_id=UUID(agent['id']),skill_id=UUID(foreign['id']),position=9));db.flush()


# 验证软归档保留运行历史，并保护内置定义的管理契约。
def test_soft_archive_preserves_history_and_builtin_contract(environment, owner_engine):
    admin,member,_,_=configured(environment)
    response=admin.post('/api/v1/admin/agents',json={'key':'draft-agent','name':'草稿助手'})
    assert response.status_code==201,response.text
    agent=response.json()
    response=admin.delete('/api/v1/admin/agents/'+agent['id'],params={'expected_version':agent['version']})
    assert response.status_code==200
    assert admin.get('/api/v1/admin/agents/'+agent['id']).status_code==404
    with Session(owner_engine) as db: assert db.get(Agent,UUID(agent['id'])).deleted_at is not None
    skill=definitions(admin,'skills')[0]
    assert admin.patch('/api/v1/admin/skills/'+skill['id'],json={'expected_version':skill['version'],'stage':'custom'}).status_code==422
    assert admin.delete('/api/v1/admin/skills/'+skill['id'],params={'expected_version':skill['version']}).status_code==409
    assert member.get('/api/v1/skills/capabilities').json()['standalone_execution_available'] is False
    assert member.post('/api/v1/skills/'+skill['id']+'/invoke',json={'version':skill['version'],'client_request_id':str(uuid4())}).status_code==501
