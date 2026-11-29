# 创建并复用使用业务账号的 MinIO 客户端，供文件和产物读写对象存储。
from functools import lru_cache

import urllib3
from minio import Minio

from app.core.config import get_settings


# 创建受限业务账号的 MinIO 客户端；根账号只用于独立初始化路径。
@lru_cache
def object_storage() -> Minio:
    s = get_settings()
    return Minio(s.minio_endpoint, access_key=s.minio_access_key, secret_key=s.minio_secret_key,
                 secure=s.minio_secure, http_client=urllib3.PoolManager(
                     timeout=urllib3.Timeout(connect=2, read=30), retries=False))
