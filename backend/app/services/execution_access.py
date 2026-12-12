"""长执行的持久撤销代次、短事务边界及独立有界探测。"""
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from time import monotonic
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.db import set_memory_scope
from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.entities import AuthSession, Membership, User
from app.services.authorization import effective_permissions, organization_lock

MESSAGES = {
    'EXECUTION_REVOKED': '本轮执行的授权已撤销，请在恢复权限后新建任务',
    'AUTHZ_CHECK_UNAVAILABLE': '无法复核执行权限，已停止；请检查服务后显式重试',
    'EXECUTION_RECOVERY_REQUIRED': '执行进程中断，已保留检查点；请核对外部结果后显式重试',
}

# 探测使用独立小连接池，普通长请求或连接池拥塞不能饿死撤权监测。
probe_engine = create_engine(get_settings().database_url, hide_parameters=True, pool_size=2, max_overflow=2,
    pool_timeout=.3, connect_args={'connect_timeout': 1, 'options': '-c statement_timeout=1200 -c lock_timeout=1000'})
ProbeSession = sessionmaker(probe_engine, expire_on_commit=False)
_probe_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='authorization-probe')
log = logging.getLogger('haigong.authorization')


async def _bounded_probe(function, *args, _recheck=True):
    """按探测实际完成时间判断是否超时，独立于事件循环投递结果的时间。"""
    submitted = monotonic()
    deadline = submitted + 2
    timing = {}

    # 在工作线程中记录回调实际开始和结束的单调时间，供外层区分队列等待、执行超时与延迟投递。
    def invoke():
        timing['started'] = monotonic()
        try:
            return function(*args)
        finally:
            timing['finished'] = monotonic()

    # 授权探测单独调度，避免排在文件解析等默认执行器任务之后。
    future = _probe_executor.submit(copy_context().run, invoke)
    try:
        async with asyncio.timeout(max(0, deadline - monotonic())):
            return await asyncio.wrap_future(future)
    except TimeoutError:
        now = monotonic()
        completed = future.done() and not future.cancelled() and 'finished' in timing
        if now < deadline and completed:
            return future.result()  # 回调自身实际抛出了 TimeoutError，应保留其错误语义。
        if completed and timing['finished'] <= deadline:
            # 事件循环被同步工作阻塞时，数据库检查可能按时完成但延迟投递。
            # 先传播检查自身的错误，再复核一次当前授权，
            # 避免卡顿期间已撤权却仍使用先前的成功结果。
            future.result()
            log.info('Authorization result delivery delayed: elapsed_ms=%d work_ms=%d',
                     round((now - submitted) * 1000),
                     round((timing['finished'] - timing['started']) * 1000))
            if _recheck:
                return await _bounded_probe(function, *args, _recheck=False)
        # 尚未开始的探测可以取消；已在线程中执行的探测可能稍后结束，其结果不再用于本次授权。
        future.cancel()
        error = TimeoutError('Authorization probe exceeded its bounded deadline')
        error.probe_timings = {
            'probe_elapsed_ms': round((now - submitted) * 1000),
            'probe_queue_ms': round((timing.get('started', now) - submitted) * 1000),
            'probe_work_ms': round((timing.get('finished', now) - timing.get('started', now)) * 1000),
            'probe_status': 'queued' if 'started' not in timing else 'late' if 'finished' in timing else 'running'}
        raise error from None
    except BaseException:
        future.cancel()
        raise


# 持有组织共享锁后设置成员数据范围并读取最新记录，缺少成员或执行代次不符时立即停止。
def boundary(db: Session, org: UUID, owner: UUID, epoch: int | None = None) -> Membership:
    organization_lock(db, org, shared=True)
    set_memory_scope(db, org, owner)
    member = db.scalar(select(Membership).where(Membership.id == owner, Membership.org_id == org)
                       .execution_options(populate_existing=True))
    if not member or (epoch is not None and member.execution_epoch != epoch):
        raise ModelCallError('EXECUTION_REVOKED', MESSAGES['EXECUTION_REVOKED'])
    return member


# 在用户尝试恢复前比较成员与运行的撤权代次，已撤销的旧运行即使重新授权也不能恢复。
def assert_epoch(db: Session, ctx, run) -> None:
    member = boundary(db, ctx.org_id, ctx.member.id, None)
    if run.execution_epoch != member.execution_epoch or run.last_error_code == 'EXECUTION_REVOKED':
        fail(409, 'EXECUTION_REVOKED', MESSAGES['EXECUTION_REVOKED'])


# 用独立探测连接开启短事务，校验长任务的执行身份、权限与可选会话。
def probe(org: UUID, owner: UUID, epoch: int, required: set[str], session_id: UUID | None = None) -> None:
    with ProbeSession.begin() as db:
        validate(db, org, owner, epoch, required, session_id)


# 复核执行代次、账号状态和有效权限；传入会话标识时，还检查会话归属、撤销、过期及凭据版本。
def validate(db: Session, org: UUID, owner: UUID, epoch: int, required: set[str], session_id: UUID | None = None) -> None:
    from datetime import UTC, datetime
    member = boundary(db, org, owner, epoch)
    user = db.scalar(select(User).where(User.id == member.user_id))
    if not user or not user.is_active or member.status != 'active' or not required.issubset(effective_permissions(db, org, owner)):
        raise ModelCallError('EXECUTION_REVOKED', MESSAGES['EXECUTION_REVOKED'])
    if session_id:
        session = db.get(AuthSession, session_id)
        # 除了检查成员当前权限，还要确认原登录会话仍属于同一组织和用户；过期、撤销或凭据轮换均使本次执行失去授权。
        if (not session or session.org_id != org or session.user_id != user.id or session.revoked_at
                or session.expires_at <= datetime.now(UTC) or session.user_auth_version != user.auth_version):
            raise ModelCallError('EXECUTION_REVOKED', MESSAGES['EXECUTION_REVOKED'])


# 从当前成员代次和运行记录区分已撤权与进程中断，为恢复页面返回准确原因。
def recovery_code(job: dict, model) -> str:
    with ProbeSession.begin() as db:
        member = boundary(db, job['org_id'], job['owner_id'])
        run = db.get(model, job['run_id'])
        return 'EXECUTION_REVOKED' if not run or run.execution_epoch != member.execution_epoch else 'EXECUTION_RECOVERY_REQUIRED'


# 在独立探测期限内续租；保留明确的业务错误，将数据库等异常转为权限检查不可用并停止执行。
async def bounded_renew(renew, job: dict) -> None:
    try:
        await _bounded_probe(renew, job)
    except ModelCallError:
        raise
    except Exception as error:
        from app.modules.agents.execution_diagnostics import exception_details
        raise ModelCallError('AUTHZ_CHECK_UNAVAILABLE', MESSAGES['AUTHZ_CHECK_UNAVAILABLE'],
                             details=exception_details(error, 'authorization_check')) from None


# 异步执行有时限的权限探测，区分明确撤权与探测故障，任何一种都不能被当成授权成功。
async def check(org: UUID, owner: UUID, epoch: int, required: set[str], session_id: UUID | None = None) -> None:
    try:
        await _bounded_probe(probe, org, owner, epoch, required, session_id)
    except ModelCallError:
        raise
    except Exception as error:
        from app.modules.agents.execution_diagnostics import exception_details
        raise ModelCallError('AUTHZ_CHECK_UNAVAILABLE', MESSAGES['AUTHZ_CHECK_UNAVAILABLE'],
                             details=exception_details(error, 'authorization_check')) from None


def retire_revoked(db: Session, org: UUID, owner: UUID, epoch: int) -> None:
    """在原成员 RLS 内终结旧代次活动行，释放单活跃索引；不读取他人正文。"""
    from datetime import UTC, datetime
    from app.models.agents import AgentRun, AgentJob, AgentStep
    from app.models.tasks import TaskRun, TaskJob, TaskAction
    from app.services import agent_runs, task_runs, team_runs
    for model, job_model, service, active in [
        (AgentRun, AgentJob, agent_runs, ['queued', 'running']),
        (TaskRun, TaskJob, task_runs, ['queued', 'running', 'waiting_input', 'waiting_plan', 'waiting_tool'])]:
        runs = db.scalars(select(model).where(model.org_id == org, model.owner_id == owner,
            model.execution_epoch != epoch, model.status.in_(active)).order_by(model.id).with_for_update())
        for run in runs:
            job = db.scalar(select(job_model).where(job_model.run_id == run.id).with_for_update())
            run.status, run.last_error_code, run.finished_at = 'failed', 'EXECUTION_REVOKED', datetime.now(UTC)
            # 撤权时外部动作可能已经发出。将进行中的动作记为结果未知，保留后续核对的依据。
            if isinstance(run, TaskRun):
                run.revision += 1
                team_runs.stop(db, run, 'cancelled', 'EXECUTION_REVOKED')
                for action in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id, TaskAction.status == 'running')):
                    action.status = 'failed'
                    action.result = {**action.result, 'code': 'EXECUTION_REVOKED',
                        **({'external_outcome': 'external_outcome_unknown'} if action.name != team_runs.TOOL else {})}
            else:
                for step in db.scalars(select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.status == 'running')):
                    step.status = 'failed'
                    step.details = {**step.details, 'external_outcome': 'external_outcome_unknown'}
            if job:
                job.status, job.lease_token, job.lease_until = 'failed', None, None
            service.event(db, run, 'failed', {'code': 'EXECUTION_REVOKED', 'message': MESSAGES['EXECUTION_REVOKED']})
            service.sync_message(db, run)
    db.flush()
