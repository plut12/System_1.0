# 通过 Redis 缓存成员权限并记录登录尝试，供鉴权和登录限流使用。
import hashlib
import json

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings

cache = Redis.from_url(get_settings().redis_url, decode_responses=True,
                       socket_connect_timeout=1, socket_timeout=1)


# 按成员及授权版本读取 Redis 权限缓存，未命中时调用加载器并写回。
def cached_permissions(member_id, version: int, loader) -> set[str]:
    key = f"hg:v1:perms:{member_id}:{version}"
    try:
        value = cache.get(key)
        if value is not None:
            return set(json.loads(value))
    except (RedisError, ValueError):
        pass
    result = set(loader())
    try:
        cache.setex(key, 60, json.dumps(sorted(result)))
    except RedisError:
        pass
    return result


# 按客户端 IP 和账号摘要累计限流次数，返回是否允许登录；缓存不可用时返回 None，由认证层处理。
def login_attempt(ip: str, username: str) -> bool | None:
    key = f"hg:v1:login:{ip}:{hashlib.sha256(username.encode()).hexdigest()[:16]}"
    try:
        count = cache.eval("local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],300) end; return n", 1, key)
        return count <= 10
    except RedisError:
        return None
