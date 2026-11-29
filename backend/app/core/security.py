# 实现密码哈希校验、访问令牌签发与解析，以及刷新令牌的生成和摘要计算。
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import get_settings

hasher = PasswordHasher()
_dummy_hash = hasher.hash("constant-time-unknown-user-password")


# 使用 Argon2id 生成密码哈希，调用者只持久化哈希结果。
def hash_password(password: str) -> str:
    return hasher.hash(password)


# 验证密码哈希并将不匹配或无效哈希转换为失败结果，避免暴露底层异常。
def verify_password(password: str, hashed: str | None) -> bool:
    try:
        matched = hasher.verify(hashed or _dummy_hash, password)
        return bool(hashed) and matched
    except (VerificationError, InvalidHashError):
        return False


# 生成刷新令牌的稳定摘要，用于数据库查找而不保存原始令牌。
def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# 生成高熵随机刷新凭据，原值仅交付客户端 Cookie。
def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


# 签发绑定账号、会话和组织的短期访问令牌，不把权限列表写成永久授权。
def access_token(user_id: UUID, session_id: UUID, org_id: UUID) -> str:
    now = datetime.now(UTC)
    return jwt.encode({"sub": str(user_id), "sid": str(session_id), "org": str(org_id),
                       "iat": now, "exp": now + timedelta(minutes=15),
                       "iss": "haigong-api", "aud": "haigong-web"},
                      get_settings().jwt_secret, algorithm="HS256")


# 验证签名、有效期和必要声明，拒绝仅解码但未认证的令牌内容。
def decode_access(value: str) -> dict:
    return jwt.decode(value, get_settings().jwt_secret, algorithms=["HS256"],
                      issuer="haigong-api", audience="haigong-web",
                      options={"require": ["sub", "sid", "org", "iat", "exp"]})
