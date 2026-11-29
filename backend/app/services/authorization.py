"""组织授权协调与锁后身份复核；不沿用请求开始时的权限缓存。"""
from datetime import UTC, datetime
from uuid import UUID
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from app.api.deps import Context, require
from app.core.errors import fail
from app.models.entities import AuthSession, Membership, MembershipRole, RolePermission, User


# 按组织取得事务级共享锁或排他锁，使授权读取与同组织的变更按固定顺序执行。
def organization_lock(db: Session, org_id: UUID, *, shared: bool = False) -> None:
    function = 'pg_advisory_xact_lock_shared' if shared else 'pg_advisory_xact_lock'
    db.execute(text(f'select {function}(hashtext(:org))'), {'org': str(org_id)})


# 联查成员角色和角色权限，得到该成员在指定组织内当前生效的权限集合。
def effective_permissions(db: Session, org_id: UUID, member_id: UUID) -> set[str]:
    return set(db.scalars(select(RolePermission.permission_code).join(MembershipRole,
        (MembershipRole.org_id == RolePermission.org_id) & (MembershipRole.role_id == RolePermission.role_id))
        .where(MembershipRole.org_id == org_id, MembershipRole.membership_id == member_id)))


# 取得组织锁后重新读取用户、成员状态和实际权限，再校验所需权限，防止等待锁时发生撤权。
def fresh_actor(db: Session, ctx: Context, permission: str, *, shared: bool = False) -> Context:
    organization_lock(db, ctx.org_id, shared=shared)
    user = db.scalar(select(User).where(User.id == ctx.user.id).with_for_update().execution_options(populate_existing=True))
    member = db.scalar(select(Membership).where(Membership.id == ctx.member.id, Membership.org_id == ctx.org_id)
                       .execution_options(populate_existing=True))
    session = db.scalar(select(AuthSession).where(AuthSession.id == ctx.session.id).execution_options(populate_existing=True))
    if (not user or not user.is_active or not member or member.status != 'active' or not session
            or session.user_id != user.id or session.org_id != member.org_id or session.revoked_at
            or session.expires_at <= datetime.now(UTC) or session.user_auth_version != user.auth_version):
        fail(401, 'SESSION_REVOKED', '登录或成员身份已失效')
    result = Context(user, member, session, effective_permissions(db, member.org_id, member.id))
    require(result, permission)
    return result
