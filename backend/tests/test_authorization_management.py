"""真实受限账号、隔离组织的授权管理契约；不使用 API 替身代替 RLS。"""
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.bootstrap import BUILTIN, PERMISSIONS
from app.core.db import SessionFactory, set_org
from app.models.entities import AuditLog, Membership, MembershipRole, Role, User
from tests.authorization_helpers import member_body, create_body


# 创建具有指定权限的组织自定义角色，供授权测试分配。
def role(client, permissions=(), code=None):
    response = client.post('/api/v1/admin/roles', json={'code': code or 'custom_' + uuid4().hex[:10],
        'name': '测试角色', 'permissions': list(permissions)})
    assert response.status_code == 201, response.text
    return response.json()


# 在成员列表中取回目标成员，核对服务端持久化的状态。
def member_row(client, ident):
    return next(m for m in client.get('/api/v1/admin/users?page_size=100').json()['items'] if m['id'] == str(ident))


# 验证权限目录、内置角色矩阵及有效权限的来源。
def test_catalog_builtin_matrix_and_effective_sources(environment):
    admin = environment.client('one_admin')
    catalog = admin.get('/api/v1/admin/permissions').json()['items']
    assert {p['code'] for p in catalog} == {p[0] for p in PERMISSIONS}
    assert len(catalog) == len(PERMISSIONS) and all(p['can_grant'] for p in catalog)
    roles = admin.get('/api/v1/admin/roles').json()['items']
    for r in roles:
        assert set(r['permissions']) == set(BUILTIN[r['code']][1])
        assert r['is_builtin'] and not r['can_edit'] and not r['can_delete'] and r['revision'] == 1
    member = environment.accounts['one_member']
    data = admin.get(f'/api/v1/admin/users/{member.member_id}/permissions').json()
    assert {p['code'] for p in data['permissions']} == set(BUILTIN['member'][1])
    assert all(p['roles'][0]['name'] == BUILTIN['member'][0] for p in data['permissions'])


# 验证成员变更预览、无变化提交、版本冲突与别名更新。
def test_member_preview_noop_conflict_alias_and_version(environment, owner_engine):
    admin = environment.client('one_admin'); account = environment.accounts['one_member']
    url = f'/api/v1/admin/users/{account.member_id}'
    original = member_body(admin, account.member_id, [account.role_id])
    count_before = len(admin.get('/api/v1/logs/audit').json()['items'])
    assert admin.post(url + '/preview', json=original).status_code == 200
    assert admin.patch(url, json=original).json()['authz_version'] == original['expected_authz_version']
    assert len(admin.get('/api/v1/logs/audit').json()['items']) == count_before
    changed = admin.patch(url, json={**original, 'display_name': '  组织别名  '})
    assert changed.status_code == 200, changed.text
    assert changed.json()['display_name'] == '组织别名'
    assert changed.json()['authz_version'] == original['expected_authz_version'] + 1
    assert admin.patch(url, json=original).json()['error']['code'] == 'AUTHZ_VERSION_CONFLICT'
    with Session(owner_engine) as db:
        assert db.get(User, account.user_id).display_name == '测试member'
        assert db.get(Membership, account.member_id).execution_epoch == 0
    reset = member_body(admin, account.member_id, [account.role_id], display_name=None)
    assert admin.patch(url, json=reset).json()['member_display_name'] is None
    assert admin.patch(url, json=member_body(admin, account.member_id, [account.role_id])).json()['member_display_name'] is None


# 验证成员请求模式会拒绝不完整或不允许的输入。
@pytest.mark.parametrize('change', [
    {'org_id': str(uuid4())}, {'is_builtin': True}, {'display_name': ''}, {'display_name': '   '},
    {'role_ids': []}, {'expected_role_revisions': {}}, {'expected_role_revisions': {str(uuid4()): 1}},
])
def test_member_schema_rejects_unsafe_or_incomplete_input(environment, change):
    admin = environment.client('one_admin'); account = environment.accounts['one_member']
    body = member_body(admin, account.member_id, [account.role_id])
    response = admin.patch(f'/api/v1/admin/users/{account.member_id}', json={**body, **change})
    assert response.status_code == 422, response.text


# 验证旧请求缺少必填字段时不会被解释为默认启用成员。
def test_required_fields_are_not_legacy_enable_defaults(environment):
    admin = environment.client('one_admin'); account = environment.accounts['one_member']
    body = member_body(admin, account.member_id, [account.role_id])
    for field in body:
        missing = {k: v for k, v in body.items() if k != field}
        assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=missing).status_code == 422


# 验证角色预览、修订检查、无变化提交、删除及保留编码规则。
def test_role_preview_revision_noop_delete_and_reserved_codes(environment):
    admin = environment.client('one_admin'); r = role(admin, ['chat:use'])
    path = '/api/v1/admin/roles/' + r['id']
    body = {'code': r['code'], 'name': r['name'], 'permissions': r['permissions'], 'expected_revision': r['revision']}
    assert admin.patch(path, json=body).json()['revision'] == 1
    proposal = {**body, 'permissions': []}
    preview = admin.post(path + '/preview', json=proposal).json()
    assert preview['removed_permissions'] == ['chat:use'] and preview['member_count'] == 0
    assert admin.patch(path, json=proposal).json()['revision'] == 2
    assert admin.patch(path, json=body).json()['error']['code'] == 'ROLE_VERSION_CONFLICT'
    assert admin.delete(path + '?expected_revision=1').status_code == 409
    assert admin.delete(path + '?expected_revision=2').status_code == 204
    assert admin.delete(path + '?expected_revision=2').status_code == 404
    assert any(log['action'] == 'role.delete' and log['details']['code'] == r['code'] for log in admin.get('/api/v1/logs/audit').json()['items'])
    for code in ('admin', 'member', 'auditor'):
        assert admin.post('/api/v1/admin/roles', json={'code': code, 'name': '伪造', 'permissions': []}).status_code == 422


# 验证已分配角色不能删除，移除重复授权来源不会错误撤权。
def test_assigned_role_cannot_delete_and_redundant_grants_do_not_revoke(environment, owner_engine):
    admin = environment.client('one_admin'); account = environment.accounts['one_member']
    r = role(admin, ['chat:use'])
    body = member_body(admin, account.member_id, [account.role_id, r['id']])
    assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=body).status_code == 200
    assert admin.delete('/api/v1/admin/roles/' + r['id'] + '?expected_revision=1').json()['error']['code'] == 'ROLE_IN_USE'
    change = {'code': r['code'], 'name': r['name'], 'permissions': [], 'expected_revision': 1}
    preview = admin.post('/api/v1/admin/roles/' + r['id'] + '/preview', json=change).json()
    assert preview['member_count'] == 1 and preview['stopped_member_count'] == 0
    assert admin.patch('/api/v1/admin/roles/' + r['id'], json=change).status_code == 200
    with Session(owner_engine) as db:
        assert db.get(Membership, account.member_id).execution_epoch == 0


# 验证仅有用户管理权限不能分配角色或读取审计记录。
def test_users_manage_alone_cannot_assign_member_or_read_audit(environment):
    admin, delegated = environment.client('one_admin'), environment.client('one_member')
    account = environment.accounts['one_member']; r = role(admin, ['users:manage'])
    assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=member_body(admin, account.member_id, [r['id']])).status_code == 200
    listing = delegated.get('/api/v1/admin/roles').json()['items']
    ordinary = next(r for r in listing if r['code'] == 'member')
    assert not ordinary['can_assign'] and ordinary['reasons']['assign']
    body = member_body(admin, account.member_id, [account.role_id])
    assert delegated.patch(f'/api/v1/admin/users/{account.member_id}', json=body).status_code == 403
    assert delegated.get('/api/v1/admin/permissions').status_code == 403
    assert delegated.get('/api/v1/logs/audit').status_code == 403


# 验证停用后重新启用成员不会恢复任何旧会话。
def test_disable_reenable_does_not_restore_any_old_session(environment, password):
    admin = environment.client('one_admin'); old = environment.client('one_member'); second = environment.client('one_member')
    account = environment.accounts['one_member']; path = f'/api/v1/admin/users/{account.member_id}'
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.role_id], is_active=False)).status_code == 200
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.role_id], is_active=True)).status_code == 200
    for stale in (old, second):
        assert stale.get('/api/v1/auth/me').status_code == 401
        assert stale.post('/api/v1/auth/refresh').status_code == 401
    assert environment.client('one_member').get('/api/v1/auth/me').status_code == 200


# 验证别名修改与停用只影响目标组织中的成员身份。
def test_alias_and_disable_are_scoped_to_org_not_global_account(environment, owner_engine, password):
    first_admin, second_admin = environment.client('one_admin'), environment.client('two_admin')
    first = environment.accounts['one_member']; other = environment.accounts['two_member']
    with Session(owner_engine, expire_on_commit=False) as db, db.begin():
        membership = Membership(org_id=other.org_id, user_id=first.user_id)
        db.add(membership); db.flush(); ident = membership.id
        db.add(MembershipRole(org_id=other.org_id, membership_id=ident, role_id=other.role_id))
    environment.accounts['shared'] = SimpleNamespace(username=first.username, org_slug=other.org_slug)
    shared = environment.client('shared')
    assert second_admin.patch(f'/api/v1/admin/users/{ident}', json=member_body(second_admin, ident, [other.role_id], display_name='第二组织')).status_code == 200
    assert shared.get('/api/v1/auth/me').json()['display_name'] == '第二组织'
    first_client = environment.client('one_member')
    assert first_client.get('/api/v1/auth/me').json()['display_name'] == '测试member'
    assert first_admin.patch(f'/api/v1/admin/users/{first.member_id}', json=member_body(first_admin, first.member_id, [first.role_id], is_active=False)).status_code == 200
    assert shared.get('/api/v1/auth/me').status_code == 200
    assert shared.post('/api/v1/auth/refresh').status_code == 200


# 验证角色删除的数据库策略，以及缺少租户范围时的行级隔离。
def test_role_delete_database_policy_and_empty_rls_scope(environment):
    account = environment.accounts['one_admin']
    with SessionFactory.begin() as db:
        assert not list(db.scalars(select(Role.id)))
        set_org(db, account.org_id)
        assert db.execute(delete(Role).where(Role.id == account.role_id)).rowcount == 0
        assert db.get(Role, account.role_id) is not None
        assert db.execute(delete(Role).where(Role.id == environment.accounts['two_admin'].role_id)).rowcount == 0
        attributes = db.execute(text('select rolsuper,rolbypassrls from pg_roles where rolname=current_user')).one()
        assert not any(attributes)


# 验证搜索过滤生效，且不能对其他组织的目标执行操作。
def test_search_filters_and_cross_org_targets(environment):
    admin = environment.client('one_admin'); account = environment.accounts['one_member']
    response = admin.get('/api/v1/admin/users', params={'q': account.username, 'role_id': str(account.role_id), 'status': 'active'})
    assert response.json()['total'] == 1
    assert admin.get('/api/v1/admin/users?q=not-found').json()['total'] == 0
    assert admin.get('/api/v1/admin/users?status=unknown').status_code == 422
    other = environment.accounts['two_member']
    assert admin.get(f'/api/v1/admin/users/{other.member_id}/permissions').status_code == 404
    payload = member_body(admin, account.member_id, [other.role_id])
    payload['expected_role_revisions'] = {str(other.role_id): 1}
    assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=payload).status_code == 422


# 验证多个权限来源合并后确实丢失权限时，执行代次只递增一次。
def test_union_permission_loss_increments_execution_epoch_once(environment, owner_engine):
    admin = environment.client('one_admin'); account = environment.accounts['one_member']
    r = role(admin, ['chat:use', 'logs:read'])
    path = f'/api/v1/admin/users/{account.member_id}'
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.role_id, r['id']])).status_code == 200
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.role_id])).status_code == 200
    with Session(owner_engine) as db:
        assert db.get(Membership, account.member_id).execution_epoch == 1
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.role_id], is_active=False)).status_code == 200
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.role_id], is_active=True)).status_code == 200
    with Session(owner_engine) as db:
        assert db.get(Membership, account.member_id).execution_epoch == 2


# 验证写审计记录失败时同一事务中的授权修改回滚。
def test_audit_failure_rolls_back_authorization_change(environment, owner_engine, monkeypatch):
    from app.api import admin as endpoints
    admin = environment.client('one_admin'); account = environment.accounts['one_member']
    original = member_body(admin, account.member_id, [account.role_id])
    body = member_body(admin, account.member_id, [account.roles['auditor'].id])
    # 让审计写入抛出受控错误，观察授权事务是否一起回滚。
    def unavailable(*args, **kwargs):
        raise RuntimeError('controlled audit failure')
    monkeypatch.setattr(endpoints, 'audit', unavailable)
    with pytest.raises(RuntimeError, match='controlled audit failure'):
        admin.patch(f'/api/v1/admin/users/{account.member_id}', json=body)
    with Session(owner_engine) as db:
        member = db.get(Membership, account.member_id)
        assert member.authz_version == original['expected_authz_version'] and member.execution_epoch == 0
        assert set(db.scalars(select(MembershipRole.role_id).where(MembershipRole.membership_id == account.member_id))) == {account.role_id}


# 验证缓存不可用时以数据库当前权限完成授权判断。
def test_redis_failure_falls_back_to_current_database_permissions(environment, monkeypatch):
    from redis.exceptions import RedisError
    from app.integrations.cache import cache
    admin, member = environment.client('one_admin'), environment.client('one_member')
    account = environment.accounts['one_member']
    assert member.get('/api/v1/files').status_code == 200
    # 模拟 Redis 读取故障，将查询引向数据库回退路径。
    def unavailable(*args, **kwargs):
        raise RedisError('controlled cache failure')
    monkeypatch.setattr(cache, 'get', unavailable)
    assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=member_body(admin,
        account.member_id, [account.roles['auditor'].id])).status_code == 200
    assert member.get('/api/v1/files').status_code == 403
    assert member.get('/api/v1/logs/audit').status_code == 200
