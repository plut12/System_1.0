"""验证个人收藏的幂等性、成员隔离及定义访问权限，防止收藏绕过执行检查。"""
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.models.catalog import CapabilityLibrary
from tests.test_definition_catalog import definitions, patch


# 验证能力库添加幂等，成员之间互不可见个人引用。
@pytest.mark.parametrize('kind', ['agents', 'skills'])
def test_add_is_idempotent_and_personal(environment, owner_engine, kind):
    member, admin, other = (environment.client(name) for name in ('one_member', 'one_admin', 'two_member'))
    definition = definitions(admin, kind)[0]
    url = f'/api/v1/capability-library/{kind}/{definition["id"]}'
    assert member.get('/api/v1/capability-library').json() == {'items': []}
    for _ in range(2):
        response = member.post(url)
        assert response.status_code == 200, response.text
        assert response.json()['added_version'] == definition['version']
    assert len(member.get('/api/v1/capability-library').json()['items']) == 1
    assert admin.get('/api/v1/capability-library').json() == {'items': []}
    assert other.get('/api/v1/capability-library').json() == {'items': []}
    assert other.post(url).status_code == 404
    # 移除其他成员的收藏标识不能改变对方的列表。
    assert admin.delete(url).status_code == 204
    assert len(member.get('/api/v1/capability-library').json()['items']) == 1
    assert member.delete(url).status_code == 204
    assert member.delete(url).status_code == 204
    assert member.get('/api/v1/capability-library').json() == {'items': []}


# 验证个人移除不破坏定义和已有会话，显示与启用规则保持独立。
def test_definition_controls_and_existing_conversation_survive_removal(environment):
    member, admin = environment.client('one_member'), environment.client('one_admin')
    skill = definitions(admin, 'skills')[0]
    url = f'/api/v1/capability-library/skills/{skill["id"]}'
    assert member.post(url).status_code == 200
    chat = member.post('/api/v1/conversations', json={'title': '个人技能测试', 'skill_id': skill['id']})
    assert chat.status_code == 201, chat.text
    assert member.delete(url).status_code == 204
    assert member.get('/api/v1/conversations/' + chat.json()['id']).json()['skill_id'] == skill['id']
    skill = patch(admin, 'skills', skill, is_visible=False)
    assert member.post(url).status_code == 409
    skill = patch(admin, 'skills', skill, is_visible=True, is_enabled=False)
    assert member.post(url).status_code == 409
    unavailable = member.post('/api/v1/conversations', json={'title': '已停用', 'skill_id': skill['id']})
    assert unavailable.status_code == 409


# 验证个人能力库在受限数据库连接下也强制成员隔离。
def test_library_has_database_enforced_member_isolation(environment, owner_engine):
    member, admin = environment.client('one_member'), environment.client('one_admin')
    agent = definitions(admin, 'agents')[0]
    assert member.post('/api/v1/capability-library/agents/' + agent['id']).status_code == 200
    for account_name, expected in [('one_member', 1), ('one_admin', 0), ('two_member', 0)]:
        account = environment.accounts[account_name]
        with SessionFactory.begin() as db:
            set_memory_scope(db, account.org_id, account.member_id)
            # 查询不添加应用层 WHERE 条件，单独验证 PostgreSQL 自身的行隔离。
            assert db.scalar(select(func.count()).select_from(CapabilityLibrary)) == expected
    with Session(owner_engine) as db:
        flags = db.execute(text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid='capability_library'::regclass")).one()
        assert flags == (True, True)


# 验证无效或双重能力目标及缺少权限的添加请求被拒绝。
def test_invalid_target_and_missing_permissions_are_rejected(environment):
    admin, auditor = environment.client('one_admin'), environment.client('one_auditor')
    agent = definitions(admin, 'agents')[0]
    assert auditor.post('/api/v1/capability-library/agents/' + agent['id']).status_code == 403
    assert auditor.get('/api/v1/capability-library').status_code == 403
    assert admin.post('/api/v1/capability-library/tools/' + agent['id']).status_code == 422
