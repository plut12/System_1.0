"""在集成测试开始前探测所需依赖，提前报告不可用的服务。

检查失败时不输出已配置的账号凭据。
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))


# 逐项探测集成测试依赖，失败时返回非零退出码，供测试入口提前中止。
def main() -> int:
    from sqlalchemy import text
    from app.core.db import engine
    from app.core.config import get_settings
    from app.integrations.cache import cache
    from app.integrations.storage import object_storage
    checks = [('postgres', lambda: engine.connect()), ('redis', cache.ping),
              ('minio', lambda: object_storage().bucket_exists(get_settings().minio_bucket))]
    try:
        for name, check in checks:
            try:
                result = check()
                if name == 'postgres':
                    with result as connection:
                        connection.execute(text('select 1'))
                elif not result:
                    raise RuntimeError('not ready')
            except Exception:
                print(f'Integration test prerequisite unavailable: {name}. Start configured services and retry.')
                return 1
        try:
            from pymilvus import MilvusClient
            settings = get_settings()
            client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token, timeout=3)
            try:
                client.list_collections(timeout=3)
            finally:
                client.close()
        except Exception:
            print('Integration test prerequisite unavailable: milvus. Start configured services and retry.')
            return 1
        print('Integration test prerequisites ready')
        return 0
    finally:
        engine.dispose()


if __name__ == '__main__':
    raise SystemExit(main())
