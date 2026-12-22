"""组织成员、角色管理；预览和保存共享规则，写入始终重新授权。"""
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import CTX, DB, require
from app.core.errors import fail
from app.core.security import hash_password
from app.models.entities import AuthSession, Membership, MembershipRole, Permission, Role, RolePermission, User
from app.schemas import RoleIn, RoleUpdate, UserCreate, UserUpdate
from app.services.audit import audit
from app.services.authorization import effective_permissions, fresh_actor

router = APIRouter(prefix='/admin', tags=['权限管理'])
RESERVED = {'admin', 'member', 'auditor'}


# 按组织和角色查询权限编码，排序后用于展示或计算授权差异。
def role_permissions(db, org_id, role_id):
    return sorted(db.scalars(select(RolePermission.permission_code).where(
        RolePermission.org_id == org_id, RolePermission.role_id == role_id)))


# 校验角色归属、修订号及操作者可授予的权限范围，返回角色和权限并集。
def checked_roles(db, ctx, role_ids, revisions):
    ids = set(role_ids)
    if set(revisions) != ids or any(value < 1 for value in revisions.values()):
        fail(422, 'INVALID_ROLE_REVISIONS', '请提交所有目标角色的完整版本')
    roles = list(db.scalars(select(Role).where(Role.org_id == ctx.org_id, Role.id.in_(ids)).order_by(Role.id)))
    if len(roles) != len(ids):
        fail(422, 'INVALID_ROLES', '请选择当前组织的有效角色')
    if any(role.revision != revisions[role.id] for role in roles):
        fail(409, 'ROLE_VERSION_CONFLICT', '角色已更新，请重新加载后核对')
    granted = set(db.scalars(select(RolePermission.permission_code).where(
        RolePermission.org_id == ctx.org_id, RolePermission.role_id.in_(ids))))
    if not granted.issubset(ctx.permissions):
        fail(403, 'PRIVILEGE_ESCALATION', '不能授予超出自身范围的权限')
    return roles, granted


# 在成员所在组织内联查角色关系，供成员详情和授权预览复用。
def user_roles(db, member):
    return list(db.scalars(select(Role).join(MembershipRole, Role.id == MembershipRole.role_id).where(
        MembershipRole.membership_id == member.id, MembershipRole.org_id == member.org_id).order_by(Role.code)))


# 组装成员的身份、角色、授权版本和可编辑状态，供管理界面使用。
def user_dict(db, user, member, ctx):
    roles = user_roles(db, member)
    editable = effective_permissions(db, member.org_id, member.id).issubset(ctx.permissions)
    return {'id': member.id, 'user_id': user.id, 'username': user.username,
        'display_name': member.display_name or user.display_name, 'member_display_name': member.display_name,
        'is_active': user.is_active and member.status == 'active', 'account_is_active': user.is_active,
        'membership_status': member.status, 'authz_version': member.authz_version, 'created_at': member.created_at,
        'can_edit': editable, 'reason': '' if editable else '目标成员的权限超出您的可管理范围',
        'roles': [{'id': r.id, 'code': r.code, 'name': r.name, 'revision': r.revision} for r in roles]}


# 汇总角色权限和关联成员数，结合操作者权限判断该角色能否编辑。
def role_dict(db, ctx, role):
    permissions = role_permissions(db, ctx.org_id, role.id)
    count = db.scalar(select(func.count()).select_from(MembershipRole).where(
        MembershipRole.org_id == ctx.org_id, MembershipRole.role_id == role.id))
    within = set(permissions).issubset(ctx.permissions)
    editable = 'roles:manage' in ctx.permissions and within and not role.is_builtin
    return {'id': role.id, 'code': role.code, 'name': role.name, 'is_builtin': role.is_builtin,
        'permissions': permissions, 'revision': role.revision, 'member_count': count,
        'can_assign': 'users:manage' in ctx.permissions and within, 'can_edit': editable,
        'can_delete': editable and count == 0,
        'reasons': {'assign': '' if within else '角色包含超出您当前有效权限的授权',
            'edit': '内置角色受保护' if role.is_builtin else ('' if within else '角色权限超出您的管理范围'),
            'delete': '请先调整已分配的成员角色' if count else ('内置角色受保护' if role.is_builtin else '')}}


# 在当前组织按搜索条件查询成员；总数和分页数据使用同一过滤条件。
@router.get('/users')
def list_users(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
               q: str = Query('', max_length=64), status: str | None = Query(None, pattern='^(active|disabled)$'),
               role_id: UUID | None = None):
    require(ctx, 'users:manage')
    query = select(User, Membership).join(Membership, User.id == Membership.user_id).where(Membership.org_id == ctx.org_id)
    if q.strip():
        pattern = '%' + q.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        query = query.where(or_(User.username.ilike(pattern, escape='\\'),
            func.coalesce(Membership.display_name, User.display_name).ilike(pattern, escape='\\')))
    if status:
        query = query.where(Membership.status == status)
    if role_id:
        query = query.where(Membership.id.in_(select(MembershipRole.membership_id).where(
            MembershipRole.org_id == ctx.org_id, MembershipRole.role_id == role_id)))
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(Membership.created_at.desc(), Membership.id).offset((page - 1) * page_size).limit(page_size))
    return {'items': [user_dict(db, u, m, ctx) for u, m in rows], 'total': count, 'page': page, 'page_size': page_size}


# 重新核对操作者及可分配角色，在嵌套事务内创建账号、成员关系和角色关联，并记录审计。
@router.post('/users', status_code=201)
def create_user(body: UserCreate, request: Request, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'users:manage')
    roles, _ = checked_roles(db, ctx, body.role_ids, body.expected_role_revisions)
    try:
        with db.begin_nested():
            user = User(username=body.username, display_name=body.display_name, password_hash=hash_password(body.password))
            db.add(user); db.flush()
            member = Membership(org_id=ctx.org_id, user_id=user.id, display_name=body.display_name)
            db.add(member); db.flush()
            db.add_all([MembershipRole(org_id=ctx.org_id, membership_id=member.id, role_id=r.id) for r in roles])
            db.flush()
    except IntegrityError:
        fail(409, 'USERNAME_EXISTS', '该账号已存在')
    audit(db, ctx, request, 'user.create', 'membership', member.id,
          {'roles': [r.code for r in roles], 'authz_version': member.authz_version})
    return user_dict(db, user, member, ctx)


# 基于最新成员状态和表单版本计算拟议变更，检查权限边界并给出角色差异及撤权影响。
def member_proposal(db, ctx, member_id, body):
    member = db.scalar(select(Membership).where(Membership.id == member_id, Membership.org_id == ctx.org_id)
                       .execution_options(populate_existing=True))
    if not member:
        fail(404, 'NOT_FOUND', '成员不存在')
    before = effective_permissions(db, ctx.org_id, member.id)
    if not before.issubset(ctx.permissions):
        fail(403, 'PRIVILEGED_MEMBER', '不能修改授权范围高于自己的成员')
    if member.authz_version != body.expected_authz_version:
        fail(409, 'AUTHZ_VERSION_CONFLICT', '成员资料或授权已更新，请重新加载后核对')
    roles, after = checked_roles(db, ctx, body.role_ids, body.expected_role_revisions)
    user, current = db.get(User, member.user_id), user_roles(db, member)
    was_admin = user.is_active and member.status == 'active' and any(r.is_builtin and r.code == 'admin' for r in current)
    remains_admin = body.is_active and any(r.is_builtin and r.code == 'admin' for r in roles)
    if was_admin and not remains_admin:
        count = db.scalar(select(func.count()).select_from(Membership).join(User, User.id == Membership.user_id)
            .join(MembershipRole, Membership.id == MembershipRole.membership_id).join(Role, Role.id == MembershipRole.role_id)
            .where(Membership.org_id == ctx.org_id, Membership.status == 'active', User.is_active.is_(True),
                   Role.org_id == ctx.org_id, Role.is_builtin.is_(True), Role.code == 'admin'))
        if count <= 1:
            fail(409, 'LAST_ADMIN', '必须保留至少一位启用的组织管理员')
    proposal = {'added_permissions': sorted(after - before), 'removed_permissions': sorted(before - after),
        'added_roles': sorted(str(r.id) for r in roles if r.id not in {c.id for c in current}),
        'removed_roles': sorted(str(r.id) for r in current if r.id not in {c.id for c in roles}),
        'authz_version': member.authz_version, 'expected_role_revisions': {str(r.id): r.revision for r in roles},
        'stops_existing_execution': (member.status == 'active' and not body.is_active) or bool(before - after),
        'affects_self': member.id == ctx.member.id, 'is_active': body.is_active}
    changed = (member.display_name != body.display_name or (member.status == 'active') != body.is_active
               or {r.id for r in current} != {r.id for r in roles})
    return member, user, roles, proposal, changed


# 重新验证操作者权限，只返回拟议的成员变更，不写入成员或角色记录。
@router.post('/users/{member_id}/preview')
def preview_user(member_id: UUID, body: UserUpdate, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'users:manage', shared=True)
    return member_proposal(db, ctx, member_id, body)[3]


# 复核版本与授权后修改成员及角色关系；按变更影响更新授权版本和会话，再写入审计。
@router.patch('/users/{member_id}')
def update_user(member_id: UUID, body: UserUpdate, request: Request, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'users:manage')
    member, user, roles, proposal, changed = member_proposal(db, ctx, member_id, body)
    if changed:
        old = {'role_ids': sorted(str(r.id) for r in user_roles(db, member)), 'status': member.status,
               'member_display_name': member.display_name,
               'authz_version': member.authz_version, 'execution_epoch': member.execution_epoch}
        disabled = member.status == 'active' and not body.is_active
        member.display_name, member.status = body.display_name, 'active' if body.is_active else 'disabled'
        member.authz_version += 1
        if proposal['stops_existing_execution']:
            member.execution_epoch += 1
        revoked = 0
        if disabled:
            revoked = db.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.org_id == ctx.org_id,
                AuthSession.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC))).rowcount
        db.execute(delete(MembershipRole).where(MembershipRole.org_id == ctx.org_id, MembershipRole.membership_id == member.id))
        db.add_all([MembershipRole(org_id=ctx.org_id, membership_id=member.id, role_id=r.id) for r in roles])
        db.flush()
        audit(db, ctx, request, 'user.update', 'membership', member.id,
              {'before': old, 'after': {'role_ids': sorted(str(r.id) for r in roles), 'status': member.status,
                'member_display_name': member.display_name,
                'authz_version': member.authz_version, 'execution_epoch': member.execution_epoch},
               'added_permissions': proposal['added_permissions'], 'removed_permissions': proposal['removed_permissions'],
               'sessions_revoked': revoked})
    return user_dict(db, user, member, ctx)


# 列出本组织成员有效权限及各项权限的角色来源，供管理员解释当前授权。
@router.get('/users/{member_id}/permissions')
def member_permissions(member_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'users:manage')
    member = db.scalar(select(Membership).where(Membership.id == member_id, Membership.org_id == ctx.org_id))
    if not member:
        fail(404, 'NOT_FOUND', '成员不存在')
    rows = db.execute(select(RolePermission.permission_code, Role.id, Role.name).join(Role, Role.id == RolePermission.role_id)
        .join(MembershipRole, (MembershipRole.role_id == Role.id) & (MembershipRole.org_id == Role.org_id))
        .where(Role.org_id == ctx.org_id, MembershipRole.membership_id == member.id).order_by(RolePermission.permission_code, Role.code))
    sources = {}
    for code, ident, name in rows:
        sources.setdefault(code, []).append({'id': ident, 'name': name})
    return {'membership_id': member.id, 'authz_version': member.authz_version,
            'permissions': [{'code': code, 'roles': roles} for code, roles in sources.items()]}


# 按组织列出角色，并为每个角色计算当前操作者可查看的管理信息。
@router.get('/roles')
def list_roles(db: DB, ctx: CTX):
    if not ({'roles:manage', 'users:manage'} & ctx.permissions):
        fail(403, 'FORBIDDEN', '没有执行此操作的权限')
    return {'items': [role_dict(db, ctx, r) for r in db.scalars(select(Role).where(Role.org_id == ctx.org_id).order_by(Role.created_at))]}


# 按模块返回权限字典，标明哪些权限可以由当前操作者授予。
@router.get('/permissions')
def list_permissions(db: DB, ctx: CTX):
    require(ctx, 'roles:manage')
    return {'items': [{'code': p.code, 'name': p.name, 'module': p.module, 'can_grant': p.code in ctx.permissions,
        'reason': '' if p.code in ctx.permissions else '超出您当前有效权限的范围',
        'hint': '还需组织管理员身份' if p.code in {'agents:manage', 'skills:manage'} else
                ('仅扩大本组织文件读取范围，不授予删除权' if p.code == 'files:read_all' else '')}
        for p in db.scalars(select(Permission).order_by(Permission.module, Permission.code))]}


# 拒绝不存在的权限编码和超出操作者有效权限集合的授权请求。
def validate_permissions(db, ctx, permissions):
    from app.core.config import get_settings
    if get_settings().sandbox_code_desktop_engine and 'execution:sandbox_code' in permissions:
        fail(403, 'CODE_SCOPE', '本机自主编程仅限指定组织的内置管理员')
    valid = set(db.scalars(select(Permission.code)))
    if not set(permissions).issubset(valid):
        fail(422, 'INVALID_PERMISSIONS', '包含未知权限')
    if not set(permissions).issubset(ctx.permissions):
        fail(403, 'PRIVILEGE_ESCALATION', '不能授予超出自身范围的权限')


# 校验权限集合后创建自定义角色及其权限关联，记录创建操作。
@router.post('/roles', status_code=201)
def create_role(body: RoleIn, request: Request, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'roles:manage')
    if body.code in RESERVED:
        fail(422, 'RESERVED_ROLE_CODE', '该编码保留给内置角色')
    validate_permissions(db, ctx, body.permissions)
    try:
        with db.begin_nested():
            role = Role(org_id=ctx.org_id, code=body.code, name=body.name)
            db.add(role); db.flush()
            db.add_all([RolePermission(org_id=ctx.org_id, role_id=role.id, permission_code=p) for p in set(body.permissions)])
            db.flush()
    except IntegrityError:
        fail(409, 'ROLE_EXISTS', '角色编码已存在')
    audit(db, ctx, request, 'role.create', 'role', role.id, {'code': role.code, 'name': role.name,
          'permissions': sorted(set(body.permissions)), 'revision': role.revision})
    return role_dict(db, ctx, role)


# 按当前组织重新读取角色，检查内置角色保护、修订号和操作者的权限上限。
def editable_role(db, ctx, role_id, revision):
    role = db.scalar(select(Role).where(Role.id == role_id, Role.org_id == ctx.org_id).execution_options(populate_existing=True))
    if not role:
        fail(404, 'NOT_FOUND', '角色不存在')
    if role.is_builtin:
        fail(409, 'BUILTIN_ROLE', '内置角色受保护，请新建自定义角色')
    if not set(role_permissions(db, ctx.org_id, role.id)).issubset(ctx.permissions):
        fail(403, 'PRIVILEGED_ROLE', '不能修改授权范围高于自己的角色')
    if role.revision != revision:
        fail(409, 'ROLE_VERSION_CONFLICT', '角色已更新，请重新加载后核对')
    return role


# 计算修改角色前后的权限差异、关联成员和会受撤权影响的运行。
def role_proposal(db, ctx, role_id, body):
    role = editable_role(db, ctx, role_id, body.expected_revision)
    validate_permissions(db, ctx, body.permissions)
    if body.code != role.code:
        fail(422, 'IMMUTABLE_CODE', '创建后不能修改角色编码')
    before, after = set(role_permissions(db, ctx.org_id, role.id)), set(body.permissions)
    members = list(db.scalars(select(Membership).join(MembershipRole, Membership.id == MembershipRole.membership_id).where(
        MembershipRole.org_id == ctx.org_id, MembershipRole.role_id == role.id).order_by(Membership.id)))
    stopped = []
    for member in members:
        other = set(db.scalars(select(RolePermission.permission_code).join(MembershipRole,
            (MembershipRole.role_id == RolePermission.role_id) & (MembershipRole.org_id == RolePermission.org_id))
            .where(MembershipRole.org_id == ctx.org_id, MembershipRole.membership_id == member.id,
                   MembershipRole.role_id != role.id)))
        if (other | before) - (other | after):
            stopped.append(member.id)
    return role, members, stopped, {'added_permissions': sorted(after - before), 'removed_permissions': sorted(before - after),
        'member_count': len(members), 'stopped_member_count': len(stopped), 'revision': role.revision}


# 基于当前操作者和角色版本生成变更预览，用于保存前核对影响。
@router.post('/roles/{role_id}/preview')
def preview_role(role_id: UUID, body: RoleUpdate, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'roles:manage', shared=True)
    return role_proposal(db, ctx, role_id, body)[3]


# 重新计算变更后替换角色权限并更新受影响成员的授权状态，记录角色修订与审计。
@router.patch('/roles/{role_id}')
def update_role(role_id: UUID, body: RoleUpdate, request: Request, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'roles:manage')
    role, members, stopped, proposal = role_proposal(db, ctx, role_id, body)
    before = role_permissions(db, ctx.org_id, role.id)
    changed_permissions = set(before) != set(body.permissions)
    if role.name != body.name or changed_permissions:
        old_revision = role.revision
        old_name = role.name
        if changed_permissions:
            list(db.scalars(select(Membership).where(Membership.id.in_([m.id for m in members])).order_by(Membership.id).with_for_update()))
        role.name, role.revision = body.name, role.revision + 1
        if changed_permissions:
            db.execute(delete(RolePermission).where(RolePermission.org_id == ctx.org_id, RolePermission.role_id == role.id))
            db.add_all([RolePermission(org_id=ctx.org_id, role_id=role.id, permission_code=p) for p in set(body.permissions)])
            for member in members:
                member.authz_version += 1
                if member.id in stopped:
                    member.execution_epoch += 1
        db.flush()
        audit(db, ctx, request, 'role.update', 'role', role.id, {'code': role.code, 'before_name': old_name, 'name': role.name,
            'before_permissions': before,
            'after_permissions': sorted(set(body.permissions)), 'before_revision': old_revision,
            'revision': role.revision, 'member_count': len(members), 'stopped_member_count': len(stopped)})
    return role_dict(db, ctx, role)


# 核对预期修订号并拒绝删除仍被分配的角色，删除成功后返回空响应。
@router.delete('/roles/{role_id}', status_code=204)
def delete_role(role_id: UUID, request: Request, db: DB, ctx: CTX, expected_revision: int = Query(..., ge=1)):
    ctx = fresh_actor(db, ctx, 'roles:manage')
    role = editable_role(db, ctx, role_id, expected_revision)
    if db.scalar(select(MembershipRole.role_id).where(MembershipRole.org_id == ctx.org_id, MembershipRole.role_id == role.id).limit(1)):
        fail(409, 'ROLE_IN_USE', '角色已分配，请先调整成员角色')
    snapshot = {'code': role.code, 'name': role.name, 'revision': role.revision,
                'permissions': role_permissions(db, ctx.org_id, role.id)}
    db.execute(delete(RolePermission).where(RolePermission.org_id == ctx.org_id, RolePermission.role_id == role.id))
    db.delete(role)
    audit(db, ctx, request, 'role.delete', 'role', role.id, snapshot)
    db.flush()
    return Response(status_code=204)

