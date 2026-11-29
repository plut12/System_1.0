"""独立知识库 Worker：持久队列、令牌租约、有限恢复与健康心跳。"""
import asyncio
import logging
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import create_engine, func, or_, select, text
from sqlalchemy.orm import Session
from sqlalchemy.engine import Engine

from app.core.config import get_settings
from app.integrations.cache import cache
from app.integrations.models import ModelCallError
from app.models.knowledge import KnowledgeJob
from app.modules.rag import ingestion

log = logging.getLogger('haigong.rag')


# 通过受限调度连接和 SKIP LOCKED 领取到期任务，为本轮分配新租约令牌。
def claim(engine: Engine, org_id: UUID | None = None) -> dict | None:
    with Session(engine, expire_on_commit=False) as db, db.begin():
        db.execute(text("select set_config('app.knowledge_protocol','2',true)"))
        now = db.scalar(select(func.clock_timestamp()))
        query = select(KnowledgeJob).where(or_(
            (KnowledgeJob.status == 'queued') & (KnowledgeJob.available_at <= now),
            (KnowledgeJob.status == 'running') & (KnowledgeJob.lease_until < now)))
        if org_id:
            query = query.where(KnowledgeJob.org_id == org_id)
        job = db.scalar(query.order_by(KnowledgeJob.available_at, KnowledgeJob.id).with_for_update(skip_locked=True).limit(1))
        if not job:
            return None
        exhausted = job.attempts >= 3
        job.status, job.lease_token, job.lease_until = 'running', uuid4(), now + timedelta(seconds=60)
        if not exhausted:
            job.attempts += 1
        return {**{column.name: getattr(job, column.name) for column in KnowledgeJob.__table__.columns}, 'exhausted': exhausted}


# 执行一项任务并持续续租，超时、取消和租约耗尽写入可重试终态。
async def process_one(engine: Engine, org_id: UUID | None = None) -> bool:
    job = await asyncio.to_thread(claim, engine, org_id)
    if not job:
        return False
    if job['exhausted']:
        await asyncio.to_thread(ingestion.finish_error, job, 'RAG_WORKER_LOST')
        return True
    task = asyncio.create_task(asyncio.to_thread(ingestion.execute, job))
    try:
        async with asyncio.timeout(get_settings().rag_job_timeout_seconds):
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                if not task.done():
                    await asyncio.to_thread(ingestion.renew, job)
            await task
    except BaseException as exc:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        code = exc.code if isinstance(exc, ModelCallError) else 'RAG_TIMEOUT' if isinstance(exc, TimeoutError) else 'RAG_PARSE_FAILED'
        if not isinstance(exc, ingestion.LeaseLost):
            await asyncio.to_thread(ingestion.finish_error, job, code)
            log.info('Knowledge job stopped with code %s', code)
        if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
    return True


# 运行独立知识队列和 Redis 健康心跳，退出时释放数据库引擎。
async def main() -> None:
    settings = get_settings()
    engine = create_engine(settings.rag_worker_database_url or settings.agent_worker_database_url,
        pool_pre_ping=True, hide_parameters=True, connect_args={'connect_timeout': 5})
    # 定期在线程中写入有有效期的入库进程心跳，缓存暂时不可用时记录错误并继续轮询。
    async def heartbeat():
        while True:
            try:
                await asyncio.to_thread(cache.set, 'hg:v1:rag-worker:heartbeat', 'ok', ex=20)
            except Exception:
                log.warning('Knowledge worker heartbeat unavailable')
            await asyncio.sleep(5)
    beat = asyncio.create_task(heartbeat())
    try:
        while True:
            try:
                if not await process_one(engine):
                    await asyncio.sleep(1)
            except Exception:
                log.exception('Knowledge worker iteration failed')
                await asyncio.sleep(2)
    finally:
        beat.cancel()
        await asyncio.gather(beat, return_exceptions=True)
        engine.dispose()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
