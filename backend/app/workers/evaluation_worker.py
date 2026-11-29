"""从独立评测队列领取任务、续租并记录试次结果和事件。

此队列只处理评测试次，不会领取个人专家或规划任务。
"""
import asyncio
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import create_engine, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.secrets import decrypt_api_key
from app.integrations.cache import cache
from app.integrations.models import ModelCallError, ModelConnection
from app.models import academic, agents, knowledge  # noqa: F401  # 独立启动时注册外键引用的模型。
from app.models.entities import ModelConfig
from app.models.evaluations import (EvaluationDataset as Dataset, EvaluationRun as Run, EvaluationTrial as Trial,
    EvaluationJob as Job, EvaluationEvent as Event)
from app.modules.evaluations.grading import grade
from app.modules.evaluations.sandbox import Sandbox
from app.modules.agents.harness import safe_failure_details
from app.services import evaluations as service, execution_access as access, definition_catalog as definitions
from app.services.agent_runs import model_stamp
from app.services.authorization import effective_permissions, organization_lock

from app.workers.runtime import consume, heartbeat

log = logging.getLogger('haigong.evaluation')


# 按数据库时钟领取可用或租约过期的评测任务，使用跳过已锁行的查询避免多个消费者竞争同一试次。
def claim(engine, *, org_id=None):
    with Session(engine, expire_on_commit=False) as db, db.begin():
        now = db.scalar(select(func.clock_timestamp()))
        query = select(Job).where(or_((Job.status == 'queued') & (Job.available_at <= now),
            (Job.status == 'running') & (Job.lease_until < now)))
        if org_id is not None:
            query = query.where(Job.org_id == org_id)
        job = db.scalar(query.order_by(Job.available_at, Job.id).with_for_update(skip_locked=True).limit(1))
        if not job:
            return None
        recovering = job.status == 'running'
        job.status, job.lease_token, job.lease_until = 'running', uuid4(), now + timedelta(seconds=60)
        job.attempts += 1
        return {**{c.name: getattr(job, c.name) for c in Job.__table__.columns}, 'recovering': recovering}


# 锁定评测运行、试次及队列记录，校验租约与归属；发布结果前可要求重新核对执行权限。
def locked(db, job, *, authorize=True):
    organization_lock(db, job['org_id'], shared=True)
    set_memory_scope(db, job['org_id'], job['owner_id'])
    run = db.scalar(select(Run).where(Run.id == job['run_id']).with_for_update())
    trial = db.scalar(select(Trial).where(Trial.id == job['trial_id']).with_for_update())
    task = db.scalar(select(Job).where(Job.id == job['id']).with_for_update())
    now = db.scalar(select(func.clock_timestamp()))
    if (not run or not trial or not task or task.lease_token != job['lease_token'] or task.status != 'running'
            or run.status not in {'queued', 'running'} or trial.status not in {'queued', 'running'}
            or not task.lease_until or task.lease_until <= now):
        raise ModelCallError('EVAL_LEASE_LOST', '评测已停止或租约失效')
    if authorize:
        access.validate(db, run.org_id, run.owner_id, run.execution_epoch, service.REQUIRED)
        definitions.check_snapshot(db, run.org_id, run.snapshot['profile'], effective_permissions(db, run.org_id, run.owner_id))
    return run, trial, task


# 在独立短事务中复核任务租约，依据数据库当前时间延长本次领取的有效期。
def renew(job):
    with access.ProbeSession.begin() as db:
        _, _, task = locked(db, job)
        task.lease_until = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=60)


# 递增试次本地事件序号并保存事件，使客户端能够按游标续读。
def event(db, trial, kind, data):
    trial.event_sequence += 1
    db.add(Event(org_id=trial.org_id, owner_id=trial.owner_id, run_id=trial.run_id, trial_id=trial.id,
        sequence=trial.event_sequence, type=kind, data=data))


# 持锁复核任务后将沙箱事件和最新用量写入数据库，供进度页面增量查询。
def emit(job, kind, data, usage):
    with SessionFactory.begin() as db:
        _, trial, _ = locked(db, job)
        trial.usage = usage
        event(db, trial, kind, data)


# 核对执行代码摘要、模型快照和任务状态，仅将公开材料交给沙箱，模型凭据在使用时解密。
def prepare(job):
    with SessionFactory.begin() as db:
        run, trial, _ = locked(db, job)
        if service.runtime_digest() != service.LOADED_RUNTIME_DIGEST or service.LOADED_RUNTIME_DIGEST != run.snapshot['runtime_digest']:
            raise ModelCallError('EVAL_RUNTIME_CHANGED', '执行代码已变化，请创建新评测批次')
        model = db.get(ModelConfig, run.model_id)
        if not model or not model.is_enabled or model_stamp(model) != run.snapshot['model']:
            raise ModelCallError('EVAL_MODEL_CHANGED', '模型配置已修改或停用，请创建新批次')
        secret = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else ''
        connection = ModelConnection(model.provider, 'chat', model.base_url, model.model_name, model.temperature,
            min(model.max_tokens, run.config['max_output_tokens']), secret, context_window_tokens=model.context_window_tokens)
        dataset = db.get(Dataset, run.dataset_id)
        case = next(c for c in dataset.cases if c['id'] == trial.case_id)
        now = datetime.now(UTC)
        run.status, run.started_at = 'running', run.started_at or now
        trial.status, trial.started_at = 'running', now
        service.refresh(db, run)
        # 只有公开输入能传给评测适配器；评分断言和 reference_notes 留在评测端。
        public_case = {key: case[key] for key in ('id', 'title', 'prompt', 'material', 'clarification')}
        return run.snapshot['profile'], public_case, run.config, connection


# 持锁写入试次的成功或失败终态。成功时用私有断言对照输出和事件评分，再刷新整次评测的汇总。
def finish(job, sandbox=None, error=None, details=None):
    with SessionFactory.begin() as db:
        try:
            run, trial, task = locked(db, job, authorize=False)
        except ModelCallError as exc:
            if exc.code == 'EVAL_LEASE_LOST':
                return
            raise
        now = datetime.now(UTC)
        trial.finished_at = now
        if sandbox:
            trial.output, trial.artifacts, trial.usage = sandbox.output, sandbox.artifacts(), sandbox.usage
        if error:
            trial.status, trial.error_code = 'failed', error
            trial.outcome = ('worker_lost' if error == 'EVAL_WORKER_LOST' else
                'budget_exceeded' if error in {'EVAL_BUDGET_EXCEEDED', 'EVAL_ROUND_LIMIT'} else
                'timeout' if error in {'EVAL_TIMEOUT', 'AGENT_MODEL_TIMEOUT', 'MODEL_TIMEOUT', 'MODEL_CONNECT_TIMEOUT'} else
                'interaction_blocked' if error == 'EVAL_INTERACTION_BLOCKED' else
                'infra_error' if error.startswith(('MODEL_', 'EVAL_MODEL_', 'EVAL_RUNTIME_', 'AUTHZ_')) else 'task_fail')
            task.status = 'failed'
            event(db, trial, 'failed', {'code': error, 'outcome': trial.outcome, 'details': safe_failure_details(details)})
        else:
            case = next(c for c in db.get(Dataset, run.dataset_id).cases if c['id'] == trial.case_id)
            records = [{'sequence': e.sequence, 'type': e.type, 'data': e.data} for e in db.scalars(select(Event)
                .where(Event.trial_id == trial.id).order_by(Event.sequence))]
            trial.grades = grade(case, trial.output, records)
            trial.status = 'completed'
            trial.outcome = 'pending_review' if all(g['passed'] for g in trial.grades if g['required']) else 'assertion_fail'
            task.status = 'succeeded'
            event(db, trial, 'completed', {'auto_passed': all(g['passed'] for g in trial.grades if g['required']),
                                         'semantic_quality': 'pending_human_review'})
        task.lease_token, task.lease_until = None, None
        db.flush()
        service.refresh(db, run)


# 领取任务后运行独立沙箱，并发监控执行期限与续租；成功、失败和取消均按当前任务状态收尾。
async def process_one(engine, *, org_id=None):
    job = await asyncio.to_thread(claim, engine, org_id=org_id)
    if not job:
        return False
    if job['recovering']:
        await asyncio.to_thread(finish, job, error='EVAL_WORKER_LOST')
        return True
    sandbox, task = None, None
    try:
        profile, case, config, connection = await asyncio.to_thread(prepare, job)
        # 将单个沙箱事件交给工作线程持久化，避免同步数据库操作阻塞评测循环。
        async def on_event(kind, data, usage):
            await asyncio.to_thread(emit, job, kind, data, usage)
        sandbox = Sandbox(profile, case, config, connection, on_event)
        task = asyncio.create_task(sandbox.execute())
        async with asyncio.timeout(config['timeout_seconds']):
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                if not task.done():
                    await access.bounded_renew(renew, job)
            await task
        await asyncio.to_thread(finish, job, sandbox)
    except BaseException as exc:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        code = exc.code if isinstance(exc, ModelCallError) else 'EVAL_TIMEOUT' if isinstance(exc, TimeoutError) else 'EVAL_EXECUTION_FAILED'
        await asyncio.to_thread(finish, job, sandbox, code, getattr(exc, 'details', None))
        log.info('Evaluation trial ended: %s', code)
        if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
    return True


# 启动评测队列的消费者和健康心跳，退出时取消协程并释放数据库引擎。
async def main():
    settings = get_settings()
    if not settings.agent_worker_database_url:
        raise SystemExit('AGENT_WORKER_DATABASE_URL is required for evaluation queue dispatch')
    engine = create_engine(settings.agent_worker_database_url, hide_parameters=True, pool_pre_ping=True,
        pool_size=1, max_overflow=0, connect_args={'connect_timeout': 5})
    beat = asyncio.create_task(heartbeat(cache, 'evaluation-worker', ttl=15, interval=3))
    lanes = [asyncio.create_task(consume(lambda: process_one(engine), name=f'evaluation-{index}'))
             for index in range(settings.evaluation_worker_concurrency)]
    try:
        await asyncio.gather(*lanes)
    finally:
        for task in [beat, *lanes]:
            task.cancel()
        await asyncio.gather(beat, *lanes, return_exceptions=True)
        engine.dispose()



if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
