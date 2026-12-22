"""独立文稿 Agent Worker；持久检查点、租约续期、取消和有界恢复。"""
import asyncio
import argparse
import logging
from datetime import timedelta
from uuid import uuid4
from sqlalchemy import create_engine, func, or_, select
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.integrations.cache import cache
from app.integrations.models import ModelCallError
from app.models import knowledge  # noqa: F401  注册文件与来源模型，供独立工作进程解析外键。
from app.models.agents import AgentJob, AgentRun
from app.modules.agents.manuscript.pipeline import generate
from app.services import agent_runs as runs
from app.services import execution_access as access
from app.workers import task_worker
from app.workers.runtime import consume, heartbeat

log = logging.getLogger('haigong.agent')


# 使用 dispatcher 权限和 SKIP LOCKED 领取可执行或租约过期的任务，并分配新令牌。
def claim(engine, *, org_id=None):
    with Session(engine, expire_on_commit=False) as db, db.begin():
        # 创建任务的默认时间与租约判断必须共用 PostgreSQL 的时钟。
        now = db.scalar(select(func.clock_timestamp()))
        query = select(AgentJob).where(or_(
            (AgentJob.status == 'queued') & (AgentJob.available_at <= now),
            (AgentJob.status == 'running') & (AgentJob.lease_until < now)))
        if org_id is not None:
            query = query.where(AgentJob.org_id == org_id)
        job = db.scalar(query.order_by(AgentJob.available_at).with_for_update(skip_locked=True).limit(1))
        if not job:
            return None
        exhausted = job.attempts >= 3
        recovering = job.status == 'running'
        job.status, job.lease_token, job.lease_until = 'running', uuid4(), now + timedelta(seconds=60)
        if not exhausted:
            job.attempts += 1
        return {**{c.name: getattr(job, c.name) for c in AgentJob.__table__.columns}, 'exhausted': exhausted, 'recovering': recovering}


# 按本次租约令牌续期，检测任务已被其他 Worker 接管的情况。
def renew(job):
    with access.ProbeSession.begin() as db:
        runs.renew_lease(db, job)


# 从检查点继续各写作阶段，保存实际进度和结果后生成、发布私有文稿产物。
async def execute(job):
    initial = await asyncio.to_thread(runs.snapshot, job)
    if initial.get('project_id'):
        from app.modules.academic.workflow import execute as execute_academic
        await execute_academic(job, initial)
        return
    for name, key in [('planning', 'outline'), ('drafting', 'draft'), ('reviewing', 'document')]:
        snapshot = await asyncio.to_thread(runs.snapshot, job)
        if snapshot[key] is not None:
            continue
        await asyncio.to_thread(runs.start_step, job, name)
        connection = snapshot['connection']
        # 把模型已接收字符数转为持久阶段进度，写入时仍复核任务所有权。
        async def on_progress(characters):
            await asyncio.to_thread(runs.progress, job, name, characters)
        # 将 Harness 校验与纠正过程交给持久运行服务记录。
        async def on_trace(data):
            await asyncio.to_thread(runs.trace, job, name, data)
        value, metrics = await generate(name, connection, snapshot['window'], snapshot['brief'], snapshot['outline'], snapshot['draft'], on_progress=on_progress, definition=snapshot['definition'], on_trace=on_trace)
        await asyncio.to_thread(runs.checkpoint, job, name, value, metrics)
    snapshot = await asyncio.to_thread(runs.snapshot, job)
    await asyncio.to_thread(runs.start_step, job, 'exporting')
    await asyncio.to_thread(runs.publish, job, snapshot['document'])


# 领取并执行一项任务，安排续租并将取消或错误转换为可恢复的持久终态。
async def process_one(engine):
    job = await asyncio.to_thread(claim, engine)
    if not job:
        return False
    if job['recovering']:
        code = await asyncio.to_thread(access.recovery_code, job, AgentRun)
        await asyncio.to_thread(runs.finish_error, job, code)
        return True
    if job['exhausted']:
        await asyncio.to_thread(runs.finish_error, job, 'AGENT_WORKER_LOST')
        return True
    task = None
    try:
        budget = await asyncio.to_thread(runs.timeout_budget, job)
        task = asyncio.create_task(execute(job))
        async with asyncio.timeout(budget):
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                if not task.done():
                    await access.bounded_renew(renew, job)
            await task
    except BaseException as exc:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        code = exc.code if isinstance(exc, ModelCallError) else 'AGENT_RUN_TIMEOUT' if isinstance(exc, TimeoutError) else 'AGENT_FAILED'
        await asyncio.to_thread(runs.finish_error, job, code, getattr(exc, 'details', None))
        log.info('Agent stopped with code %s', code)
        if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
    return True


def consumer_lanes(engine, concurrency, queue='all'):
    """选择要消费的队列，保留既有默认并发策略。"""
    if queue not in {'all', 'agent', 'task'} or not 1 <= concurrency <= 8:
        raise ValueError('Invalid worker queue or concurrency')
    # 单通道下依次尝试文稿与规划消费，保持既有轮询顺序并汇总本轮是否取得任务。
    async def sequential():
        manuscript = await process_one(engine)
        autonomous = await task_worker.process_one(engine)
        return manuscript or autonomous
    if queue == 'all' and concurrency == 1:
        return [('agent-sequential', sequential)]
    prefix = 'agent' if queue == 'all' else queue
    # 专用通道只轮询指定队列；混合模式按通道序号奇偶固定分工，因此文稿等待不会占住计划通道。
    return [(f'{prefix}-{index}', (lambda: process_one(engine)) if queue == 'agent'
             or (queue == 'all' and index % 2 == 0) else (lambda: task_worker.process_one(engine)))
            for index in range(concurrency)]


# 启动 Agent Worker 主循环及健康心跳，退出时清理后台任务和数据库资源。
async def main(queue='all'):
    if queue not in {'all', 'agent', 'task'}:
        raise ValueError('Invalid worker queue')
    settings = get_settings()
    if not settings.agent_worker_database_url:
        raise SystemExit('AGENT_WORKER_DATABASE_URL is required; run init_env.py, migrations and bootstrap.')
    engine = create_engine(settings.agent_worker_database_url, hide_parameters=True, pool_pre_ping=True,
        pool_size=1, max_overflow=0, connect_args={'connect_timeout': 5})
    heartbeat_name = {'all': 'agent-worker', 'agent': 'manuscript-worker', 'task': 'task-worker'}[queue]
    beat = asyncio.create_task(heartbeat(cache, heartbeat_name, ttl=15, interval=3))
    # 每个消费通道最多占用一个有租约的任务。将规划和文稿队列分开，
    # 可避免长文稿占满通道后规划调度器无法轮询。
    lanes = [asyncio.create_task(consume(operation, name=name))
             for name, operation in consumer_lanes(engine, settings.agent_worker_concurrency, queue)]
    if queue in ('all', 'task'):
        if settings.sandbox_code_url and settings.sandbox_code_accept_new and not settings.sandbox_code_emergency_stop:
            from app.modules.agents.code_client import readiness_heartbeat
            lanes.append(asyncio.create_task(readiness_heartbeat(cache, settings)))
        from app.services.connector_transfers import clean_objects
        from app.modules.agents.sandbox_execution import clean_attempts
        async def clean_directory_transfers():
            await asyncio.to_thread(clean_objects, engine)
            return False
        lanes.append(asyncio.create_task(consume(clean_directory_transfers, name='directory-cleanup', idle=60)))
        lanes.append(asyncio.create_task(consume(lambda: clean_attempts(engine), name='sandbox-cleanup', idle=2)))
    try:
        await asyncio.gather(*lanes)
    finally:
        for task in [beat, *lanes]:
            task.cancel()
        await asyncio.gather(beat, *lanes, return_exceptions=True)
        engine.dispose()



if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Run existing Agent/Plan queues with bounded concurrency.')
    parser.add_argument('--queue', choices=['all', 'agent', 'task'], default='all',
                        help='all preserves current routing; agent/task enable separate process supervision')
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main(arguments.queue))
    except KeyboardInterrupt:
        pass
