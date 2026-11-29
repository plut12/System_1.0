# 处理登录、令牌刷新、退出和密码修改，并向客户端返回当前用户身份。
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import func, select, update

from app.api.deps import CTX, DB, permissions_for, require
from app.services.definition_catalog import is_admin
from app.core.config import get_settings
from app.core.db import SessionFactory, set_org
from app.core.errors import fail
from app.core.security import access_token, hash_password, new_refresh_token, token_hash, verify_password
from app.integrations.cache import login_attempt
from app.models.entities import AuthSession, LoginLog, Membership, Organization, RefreshToken, User
from app.schemas import ChangePasswordIn, LoginIn
from app.services.audit import audit
from app.services.authorization import organization_lock

router = APIRouter(prefix="/auth", tags=["身份"])
settings = get_settings()
COOKIE = "hg11_refresh"


# 对使用 Cookie 的认证请求检查来源，防止第三方站点借用刷新凭据。
def check_origin(request: Request):
    if request.headers.get("origin") not in settings.allowed_origins:
        fail(403, "INVALID_ORIGIN", "请求来源不被允许")


# 设置受限路径的刷新 Cookie，安全标志由环境配置决定。
def set_cookie(response: Response, value: str):
    response.set_cookie(COOKIE, value, httponly=True, secure=settings.cookie_secure,
                        samesite="lax", max_age=7 * 86400, path="/api/v1/auth")


# 记录登录成功或失败原因，不保存密码、原始令牌等秘密。
def log_login(org_id, username: str, ip: str, success: bool, reason: str):
    with SessionFactory.begin() as db:
        db.add(LoginLog(org_id=org_id, username=username, ip=ip, success=success, reason=reason))


# 执行登录限流、密码和成员校验，创建可撤销会话并返回短期访问令牌。
@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: DB):
    check_origin(request)
    username = body.username.strip().lower()
    ip = request.client.host if request.client else "unknown"
    allowed = login_attempt(ip, username)
    if allowed is None:
        allowed = db.scalar(select(func.count()).select_from(LoginLog).where(
            LoginLog.ip == ip, LoginLog.username == username,
            LoginLog.created_at > datetime.now(UTC) - timedelta(minutes=5))) < 10
    org = db.scalar(select(Organization).where(Organization.slug == body.org_slug))
    if not allowed:
        log_login(org.id if org else None, username, ip, False, "rate_limited")
        fail(429, "RATE_LIMITED", "尝试次数过多，请五分钟后再试")
    user = db.scalar(select(User).where(User.username == username))
    valid = verify_password(body.password, user.password_hash if user else None)
    member = None
    if org:
        set_org(db, org.id)
        if user:
            member = db.scalar(select(Membership).where(Membership.org_id == org.id, Membership.user_id == user.id))
    if not valid or not user or not user.is_active or not member or member.status != "active":
        log_login(org.id if org else None, username, ip, False, "invalid_credentials")
        fail(401, "INVALID_CREDENTIALS", "账号或密码错误")
    checked_hash = user.password_hash
    organization_lock(db, org.id, shared=True)
    user = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    member = db.scalar(select(Membership).where(Membership.org_id == org.id, Membership.user_id == user.id)
                       .execution_options(populate_existing=True))
    if not user.is_active or user.password_hash != checked_hash or not member or member.status != 'active':
        fail(401, 'INVALID_CREDENTIALS', '账号或密码错误')
    expires = datetime.now(UTC) + timedelta(days=7)
    session = AuthSession(user_id=user.id, org_id=org.id, expires_at=expires, user_auth_version=user.auth_version)
    db.add(session)
    db.flush()
    refresh = new_refresh_token()
    db.add(RefreshToken(session_id=session.id, token_hash=token_hash(refresh), expires_at=expires))
    log_login(org.id, username, ip, True, "success")
    set_cookie(response, refresh)
    request.state.org_id, request.state.actor_id = org.id, user.id
    return {"access_token": access_token(user.id, session.id, org.id), "token_type": "bearer"}


# 锁定并消费旧刷新令牌，轮换凭据；检测复用后撤销整个登录会话。
@router.post("/refresh")
def refresh(request: Request, response: Response, db: DB):
    check_origin(request)
    value = request.cookies.get(COOKIE)
    if not value:
        fail(401, "REFRESH_REQUIRED", "请重新登录")
    token = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash(value)))
    if not token:
        fail(401, "INVALID_REFRESH", "请重新登录")
    located = db.get(AuthSession, token.session_id)
    if not located:
        fail(401, 'INVALID_REFRESH', '请重新登录')
    organization_lock(db, located.org_id, shared=True)
    user = db.scalar(select(User).where(User.id == located.user_id).with_for_update().execution_options(populate_existing=True))
    set_org(db, located.org_id)
    member = db.scalar(select(Membership).where(Membership.user_id == located.user_id, Membership.org_id == located.org_id)
                       .execution_options(populate_existing=True))
    session = db.scalar(select(AuthSession).where(AuthSession.id == located.id).with_for_update().execution_options(populate_existing=True))
    token = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash(value)).with_for_update()
                      .execution_options(populate_existing=True))
    if not token or token.session_id != session.id:
        fail(401, 'INVALID_REFRESH', '请重新登录')
    now = datetime.now(UTC)
    if token.consumed_at:
        session.revoked_at = now
        db.commit()  # 复用检测的撤销不能被错误响应回滚。
        fail(401, "REFRESH_REUSED", "登录凭证已被使用，请重新登录")
    if session.revoked_at or session.expires_at <= now or token.expires_at <= now or not user.is_active or session.user_auth_version != user.auth_version or not member or member.status != "active":
        fail(401, "SESSION_REVOKED", "请重新登录")
    token.consumed_at = now
    replacement = new_refresh_token()
    db.add(RefreshToken(session_id=session.id, token_hash=token_hash(replacement), expires_at=session.expires_at))
    set_cookie(response, replacement)
    request.state.org_id, request.state.actor_id = session.org_id, user.id
    return {"access_token": access_token(user.id, session.id, session.org_id), "token_type": "bearer"}


# 撤销当前服务端会话并清除刷新 Cookie，使后续请求重新认证。
@router.post("/logout")
def logout(request: Request, response: Response, db: DB, ctx: CTX):
    check_origin(request)
    ctx.session.revoked_at = datetime.now(UTC)
    response.delete_cookie(COOKIE, path="/api/v1/auth", secure=settings.cookie_secure, httponly=True, samesite="lax")
    return {"ok": True}


# 返回当前账号、成员身份与权限集合，供前端建立授权状态。
@router.get("/me")
def me(ctx: CTX, db: DB):
    org = db.get(Organization, ctx.org_id)
    return {"id": ctx.user.id, "display_name": ctx.member.display_name or ctx.user.display_name, "username": ctx.user.username,
            'authz_version': ctx.member.authz_version,
            'chat_upload_to_space': ctx.member.chat_upload_to_space,
            'chat_read_attachments': ctx.member.chat_read_attachments,
            "membership_id": ctx.member.id, "org": {"id": org.id, "name": org.name},
            "permissions": sorted(ctx.permissions), 'is_system_admin': is_admin(db, ctx.org_id, ctx.member.id)}


class AttachmentPreferences(BaseModel):
    model_config = ConfigDict(extra='forbid')
    chat_upload_to_space: StrictBool
    chat_read_attachments: StrictBool


@router.put('/me/attachment-preferences')
def save_attachment_preferences(body: AttachmentPreferences, ctx: CTX, db: DB, request: Request):
    require(ctx, 'chat:use')
    ctx.member.chat_upload_to_space = body.chat_upload_to_space
    ctx.member.chat_read_attachments = body.chat_read_attachments
    audit(db, ctx, request, 'attachment.preferences', 'membership', ctx.member.id, body.model_dump())
    return body


# 验证旧密码后更新哈希并提升认证版本，撤销该账号已有登录会话。
@router.post("/change-password")
def change_password(body: ChangePasswordIn, request: Request, response: Response, db: DB, ctx: CTX):
    check_origin(request)
    # 锁定并重读凭据，避免两个密码变更请求同时使用旧密码成功。
    user = db.scalar(select(User).where(User.id == ctx.user.id).with_for_update().execution_options(populate_existing=True))
    current = body.current_password.get_secret_value()
    replacement = body.new_password.get_secret_value()
    if not verify_password(current, user.password_hash):
        fail(400, "CURRENT_PASSWORD_INVALID", "当前密码不正确")
    if current == replacement:
        fail(422, "PASSWORD_UNCHANGED", "新密码不能与当前密码相同")
    user.password_hash = hash_password(replacement)
    user.auth_version += 1
    revoked = db.execute(update(AuthSession).where(AuthSession.user_id == user.id,
        AuthSession.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC))).rowcount
    audit(db, ctx, request, "account.password_change", "user", user.id, {"sessions_revoked": revoked})
    response.delete_cookie(COOKIE, path="/api/v1/auth", secure=settings.cookie_secure, httponly=True, samesite="lax")
    return {"ok": True, "reauthentication_required": True}
