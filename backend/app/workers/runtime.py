"""为后台消费者提供共享的队列轮询、故障重试和心跳机制。"""
import asyncio
import logging
import random
from collections.abc import Awaitable, Callable

from redis.exceptions import RedisError
from sqlalchemy.exc import InterfaceError, OperationalError

log = logging.getLogger('haigong.worker')


async def consume(operation: Callable[[], Awaitable[bool]], *, name: str, idle: float = .8) -> None:
    """传播取消信号，仅在依赖故障时按有上限的退避间隔重试。"""
    failures = 0
    while True:
        try:
            worked = await operation()
            failures = 0
        except (OperationalError, InterfaceError, RedisError) as exc:
            failures += 1
            delay = min(30, .5 * 2 ** min(failures - 1, 6)) + random.uniform(0, .25)
            log.warning('Consumer %s dependency failure %s; retry in %.2fs', name, type(exc).__name__, delay)
            await asyncio.sleep(delay)
            continue
        if not worked:
            await asyncio.sleep(idle)


async def heartbeat(cache, name: str, *, ttl: int = 20, interval: float = 5) -> None:
    """将同步 Redis 操作移出事件循环，并将失败传给调用方。"""
    while True:
        try:
            await asyncio.to_thread(cache.setex, f'hg:v1:{name}:heartbeat', ttl, 'online')
        except RedisError as exc:
            log.warning('Heartbeat %s unavailable: %s', name, type(exc).__name__)
        await asyncio.sleep(interval)
