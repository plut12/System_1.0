# 从请求凭据解析当前用户、组织和有效权限，供业务路由复用身份校验。
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db, set_org, set_memory_scope
from app.core.errors import fail
from app.core.security import decode_access
from app.integrations.cache import cached_permissions
from app.models.entities import AuthSession, Membership, MembershipRole, RolePermission, User

DB = Annotated[Session, Depends(get_db, scope="function")]
bearer = HTTPBearer(auto_error=False)


@dataclass
class Context:
    user: User
    member: Membership
    session: AuthSession
    permissions: set[str]

    # 从已认证的组织成员身份取得组织 ID，避免另信任客户端参数。
    @property
    def org_id(self):
        return self.member.org_id


# 按成员及授权版本缓存权限码；角色变更后的新版本不会沿用旧缓存。
def permissions_for(db: Session, member: Membership) -> set[str]:
    # 缓存未命中时联查本组织成员角色与角色权限，返回权限码集合的来源数据。
    def load():
        return db.scalars(select(RolePermission.permission_code).join(
            MembershipRole, (MembershipRole.role_id == RolePermission.role_id) &
            (MembershipRole.org_id == RolePermission.org_id)).where(
                MembershipRole.membership_id == member.id, MembershipRole.org_id == member.org_id)).all()
    return cached_permissions(member.id, member.authz_version, load)


# 验证访问令牌、登录会话、凭据版本和成员状态，再建立请求上下文。
# 在当前事务设置组织与成员 RLS 参数，后续接口据此查询，但仍需资源归属检查。
def current_context(request: Request, db: DB,
                    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Context:
    if credentials is None:
        fail(401, "UNAUTHENTICATED", "请先登录")
    try:
        payload = decode_access(credentials.credentials)
        user_id, session_id, org_id = (UUID(payload[key]) for key in ("sub", "sid", "org"))
    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError):
        fail(401, "INVALID_TOKEN", "登录已失效，请重新登录")
    user = db.get(User, user_id)
    session = db.get(AuthSession, session_id)
    if not user or not user.is_active or not session or session.user_id != user_id or session.org_id != org_id:
        fail(401, "SESSION_REVOKED", "登录会话已失效")
    if session.revoked_at or session.expires_at <= datetime.now(UTC) or session.user_auth_version != user.auth_version:
        fail(401, "SESSION_REVOKED", "登录会话已失效")
    set_org(db, org_id)
    member = db.scalar(select(Membership).where(Membership.user_id == user_id, Membership.org_id == org_id))
    if not member or member.status != "active":
        fail(401, "ACCOUNT_DISABLED", "当前成员已停用")
    request.state.org_id, request.state.actor_id = org_id, user_id
    set_memory_scope(db, org_id, member.id)
    return Context(user, member, session, permissions_for(db, member))


CTX = Annotated[Context, Depends(current_context)]


# 缺少指定业务权限时立即抛出统一 403，不把前端隐藏按钮当作授权。
def require(ctx: Context, permission: str):
    if permission not in ctx.permissions:
        fail(403, "FORBIDDEN", "没有执行此操作的权限")
