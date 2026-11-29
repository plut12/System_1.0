"""测试租约与流式生命周期；网络等待期间不持有数据库连接。"""
import asyncio
import json
import logging
import math
from time import monotonic
from uuid import uuid4

import anyio
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.db import SessionFactory, set_org
from app.core.errors import fail
from app.integrations.cache import cache
from app.integrations.model_stream import stream_chat_test
from app.integrations.models import ModelCallError
from app.models.entities import AuditLog

logger = logging.getLogger("haigong")


# 按组织和配置取得测试租约，防止同一模型被重复测试占用服务。
def acquire_test(org_id, config_id):
    key, token = f"hg:v1:model-test:{org_id}:{config_id}", uuid4().hex
    try:
        acquired = cache.set(key, token, nx=True, ex=math.ceil(get_settings().model_request_timeout_seconds) + 30)
    except RedisError:
        fail(503, "MODEL_TEST_UNAVAILABLE", "测试协调服务暂不可用，请稍后重试")
    if not acquired:
        fail(409, "MODEL_TEST_RUNNING", "该模型已有测试正在进行，请等待完成或先取消")
    return key, token


# 令牌匹配时才释放测试租约，旧测试收尾不能覆盖后续测试。
def release_test(lease):
    try:
        cache.eval("if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0", 1, *lease)
    except RedisError:
        logger.warning("Model test lease release failed; lease will expire")


# 保存脱敏测试结果、错误码和耗时，不把上游正文或密钥写入通用审计。
def record_test(org_id, actor_id, request_id, config_id, details):
    try:
        with SessionFactory.begin() as db:
            set_org(db, org_id)
            db.add(AuditLog(org_id=org_id, actor_id=actor_id, action="model_config.test", resource_type="model_config",
                resource_id=str(config_id), request_id=request_id, details=details))
    except Exception:
        logger.error("Model test audit persistence failed", exc_info=False)


# 把模型测试事件转为浏览器 SSE，跟踪终态并在取消、断连时收尾和释放租约。
async def test_events(connection, org_id, actor_id, request_id, config_id, lease):
    queue = asyncio.Queue(maxsize=8)
    started = monotonic()
    details = {"success": False, "cancelled": True, "provider": connection.provider, "model_type": connection.model_type}

    # 在有界队列中转发真实测试输出，捕获安全错误并保证上游流被关闭。
    async def produce():
        stream = stream_chat_test(connection)
        try:
            async for event in stream:
                await queue.put(event)
        except ModelCallError as error:
            await queue.put({"type": "error", "code": error.code, "message": error.message})
        except Exception:
            logger.error("Model test stream failed", exc_info=False)
            await queue.put({"type": "error", "code": "MODEL_TEST_FAILED", "message": "模型测试未能完成，请稍后重试"})
        finally:
            with anyio.CancelScope(shield=True):
                await stream.aclose()

    worker = asyncio.create_task(produce())
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=5)
            except TimeoutError:
                event = {"type": "heartbeat", "elapsed_ms": round((monotonic() - started) * 1000)}
            if event["type"] == "result":
                result = event["result"]
                details.update(success=True, cancelled=False, latency_ms=result["latency_ms"],
                    first_content_ms=result.get("first_content_ms"), **({"diagnostics": result["diagnostics"]} if result.get("diagnostics") else {}))
            elif event["type"] == "error":
                details.update(cancelled=False, error_code=event["code"])
            yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
            if event["type"] in ("result", "error"):
                break
    finally:
        worker.cancel()
        # 客户端断开时仍完成连接清理、租约释放和短审计事务。
        with anyio.CancelScope(shield=True):
            await asyncio.gather(worker, return_exceptions=True)
            await run_in_threadpool(release_test, lease)
            details.setdefault("latency_ms", round((monotonic() - started) * 1000))
            await run_in_threadpool(record_test, org_id, actor_id, request_id, config_id, details)
