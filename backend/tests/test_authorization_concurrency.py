"""用门闩和 PostgreSQL 组织锁固定竞争顺序，避免靠 sleep 猜测事务交错。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from uuid import UUID, uuid4
import pytest

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.db import set_org
from app.models.entities import Membership, MembershipRole, Role, RolePermission, User
from app.services import authorization
from tests.authorization_helpers import member_body, create_body
from tests.test_authorization_management import role


# 验证管理员等待组织锁期间被撤权后无法继续写入。
def test_actor_revoked_while_waiting_for_org_lock_cannot_write(environment, owner_engine, monkeypatch):
    admin = environment.client('one_admin'); account = environment.accounts['one_admin']
    entered = Event(); original = authorization.organization_lock
    # 标记请求已进入取锁路径，供另一事务在锁释放前修改权限。
    def gated(db, org, **kwargs):
        entered.set(); return original(db, org, **kwargs)
    monkeypatch.setattr(authorization, 'organization_lock', gated)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(owner_engine) as db, db.begin():
            set_org(db, account.org_id); original(db, account.org_id)
            pending = pool.submit(admin.post, '/api/v1/admin/roles', json={'code': 'must_not_exist', 'name': '禁止旧授权写入', 'permissions': []})
            assert entered.wait(5)
            db.execute(delete(RolePermission).where(RolePermission.role_id == account.role_id, RolePermission.permission_code == 'roles:manage'))
            member = db.get(Membership, account.member_id); member.authz_version += 1; member.execution_epoch += 1
        response = pending.result(10)
    assert response.status_code == 403, response.text
    with Session(owner_engine) as db:
        assert db.scalar(select(Role.id).where(Role.org_id == account.org_id, Role.code == 'must_not_exist')) is None


# 验证两名管理员并发停用对方时不能同时成功。
def test_two_admins_cannot_concurrently_disable_each_other(environment, password, owner_engine):
    first = environment.client('one_admin'); account = environment.accounts['one_admin']
    username = 'other_admin_' + uuid4().hex[:10]
    created = first.post('/api/v1/admin/users', json=create_body(first, [account.role_id], username=username,
        display_name='另一管理员', password=password))
    assert created.status_code == 201, created.text
    target = created.json(); environment.cleanup_user_ids.append(UUID(target['user_id']))
    environment.accounts['extra_admin'] = SimpleNamespace(username=username, org_slug=account.org_slug)
    second = environment.client('extra_admin')
    bodies = [member_body(first, target['id'], [account.role_id], is_active=False),
              member_body(first, account.member_id, [account.role_id], is_active=False)]
    start = Barrier(2)
    # 等待并发起点后提交成员停用请求。
    def disable(client, ident, body):
        start.wait(5)
        return client.patch('/api/v1/admin/users/' + str(ident), json=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(disable, first, target['id'], bodies[0])
        b = pool.submit(disable, second, account.member_id, bodies[1])
        results = [a.result(10), b.result(10)]
    assert sorted(r.status_code for r in results) in ([200, 401], [200, 409])
    with Session(owner_engine) as db:
        enabled = db.scalar(select(func.count()).select_from(Membership).join(User, User.id == Membership.user_id)
            .join(MembershipRole, Membership.id == MembershipRole.membership_id).join(Role, Role.id == MembershipRole.role_id)
            .where(Membership.org_id == account.org_id, Membership.status == 'active', User.is_active.is_(True),
                   Role.is_builtin.is_(True), Role.code == 'admin'))
        assert enabled == 1


# 验证角色编辑与旧表单分配串行生效，避免提交过期权限。
def test_role_edit_and_old_form_assignment_are_serialized(environment, owner_engine):
    editor, assigner = environment.client('one_admin'), environment.client('one_admin')
    account = environment.accounts['one_member']; r = role(editor, ['chat:use'])
    assignment = member_body(editor, account.member_id, [r['id']])
    start = Barrier(2)
    # 等待并发起点后修改角色权限及修订号。
    def edit():
        start.wait(5)
        return editor.patch('/api/v1/admin/roles/' + r['id'], json={'code': r['code'], 'name': r['name'], 'permissions': [], 'expected_revision': 1})
    # 与角色编辑同时提交先前构造的成员角色分配。
    def assign():
        start.wait(5)
        return assigner.patch(f'/api/v1/admin/users/{account.member_id}', json=assignment)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(edit), pool.submit(assign)
        edited, assigned = a.result(10), b.result(10)
    assert edited.status_code == 200
    assert assigned.status_code in (200, 409)
    if assigned.status_code == 409:
        assert assigned.json()['error']['code'] == 'ROLE_VERSION_CONFLICT'
    else:
        with Session(owner_engine) as db:
            assert db.get(Membership, account.member_id).authz_version == 3


# 验证等待停用操作释放共享锁后重新读取成员状态。
@pytest.mark.parametrize('operation', ['login', 'refresh'])
def test_auth_waiting_for_stop_rechecks_member_after_shared_lock(environment, owner_engine, password, monkeypatch, operation):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.api import auth
    account = environment.accounts['one_member']; entered = Event()
    original = auth.organization_lock
    # 标记认证流程已到达取锁位置，再调用原始取锁逻辑。
    def gated(db, org, **kwargs):
        entered.set(); return original(db, org, **kwargs)
    with TestClient(app, headers={'Origin': 'http://127.0.0.1:15173'}) as client, ThreadPoolExecutor(max_workers=1) as pool:
        credentials = {'username': account.username, 'password': password, 'org_slug': account.org_slug}
        if operation == 'refresh':
            assert client.post('/api/v1/auth/login', json=credentials).status_code == 200
        monkeypatch.setattr(auth, 'organization_lock', gated)
        with Session(owner_engine) as db, db.begin():
            set_org(db, account.org_id); original(db, account.org_id)
            response = pool.submit(client.post, '/api/v1/auth/' + operation, **({'json': credentials} if operation == 'login' else {}))
            assert entered.wait(5)
            member = db.get(Membership, account.member_id)
            member.status, member.authz_version, member.execution_epoch = 'disabled', 2, 1
        assert response.result(10).status_code == 401


# 验证并发删除与分配角色时授权记录不会被部分移除。
def test_delete_and_assign_do_not_partially_remove_grants(environment):
    first, second = environment.client('one_admin'), environment.client('one_admin')
    account = environment.accounts['one_member']; r = role(first, ['chat:use'])
    body = member_body(first, account.member_id, [r['id']]); start = Barrier(2)
    # 与删除请求同步提交成员角色分配。
    def assign():
        start.wait(5)
        return first.patch(f'/api/v1/admin/users/{account.member_id}', json=body)
    # 携带预期修订号与分配请求同时删除角色。
    def remove():
        start.wait(5)
        return second.delete('/api/v1/admin/roles/' + r['id'] + '?expected_revision=1')
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(assign), pool.submit(remove)
        assigned, removed = a.result(10), b.result(10)
    assert (assigned.status_code, removed.status_code) in ((200, 409), (422, 204))
    if assigned.status_code == 200:
        listing = second.get('/api/v1/admin/roles').json()['items']
        assert next(item for item in listing if item['id'] == r['id'])['permissions'] == ['chat:use']
