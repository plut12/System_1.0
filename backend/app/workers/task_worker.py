"""由现有 Agent Worker 驱动的持久规划执行器；等待人工输入不占执行槽。"""
import asyncio
import logging
from datetime import timedelta
from time import monotonic
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory
from app.integrations.models import ModelCallError
from app.models.tasks import TaskJob, TaskRun
from app.modules.agents import loop_model, loop_tools
from app.modules.agents.loop_contracts import round_limit
from app.services import task_runs as runs
from app.services import execution_access as access
from app.modules.agents.execution_diagnostics import PUBLICATION_ERRORS, exception_details, execution_step

log = logging.getLogger('haigong.tasks')


# 调度账号只能访问 job；SKIP LOCKED 保证多 Worker 不重复领取同一租约。
def claim(engine, *, org_id=None):
    with Session(engine, expire_on_commit=False) as db, db.begin():
        from app.modules.agents.code_client import configured
        classes = ['standard']
        if get_settings().sandbox_code_url and configured():
            db.scalar(select(func.set_config('app.code_protocol', '3', True)))
            classes.append('code_v3')
        now = db.scalar(select(func.clock_timestamp()))
        query = select(TaskJob).where(TaskJob.execution_class.in_(classes), or_(
            (TaskJob.status == 'queued') & (TaskJob.available_at <= now),
            (TaskJob.status == 'running') & (TaskJob.lease_until < now)))
        if org_id is not None:
            query = query.where(TaskJob.org_id == org_id)
        job = db.scalar(query.order_by(TaskJob.available_at).with_for_update(skip_locked=True).limit(1))
        if not job:
            return None
        exhausted = job.attempts >= 3
        recovering = job.status == 'running'
        job.status, job.lease_token, job.lease_until = 'running', uuid4(), now + timedelta(seconds=60)
        job.attempts += 1
        return {**{c.name: getattr(job, c.name) for c in TaskJob.__table__.columns}, 'exhausted': exhausted, 'recovering': recovering}


# 执行期间复核取消和权限并续租，进程中断后可由另一个 Worker 回收。
def renew(job):
    with access.ProbeSession.begin() as db:
        # 检查授权无需获取进度行的写锁；
        # 提交检查点时，发布事务可能正短暂占用这些行。
        runs.locked(db, job, lock_rows=False)
        task = db.scalar(select(TaskJob).where(TaskJob.id == job['id'], TaskJob.org_id == job['org_id'],
            TaskJob.owner_id == job['owner_id']).with_for_update(skip_locked=True)
            .execution_options(populate_existing=True))
        if task is None:
            return  # 本轮已通过授权检查，在下一个轮询周期再尝试延长租约。
        now = db.scalar(select(func.clock_timestamp()))
        if (task.status != 'running' or task.lease_token != job['lease_token']
                or task.lease_until is None or task.lease_until <= now):
            raise ModelCallError('TASK_LEASE_LOST', '任务租约已失效或由其他执行器接管')
        task.lease_until = now + timedelta(seconds=60)


# 参数或计划契约违反时给模型真实纠正观察，同时消耗轮数，避免无限自纠正。
def rejection(job, code, message, action=None):
    import copy
    with SessionFactory.begin() as db:
        run, _, _ = runs.locked(db, job)
        run.rounds += 1
        if run.rounds >= round_limit(run.state):
            raise ModelCallError('TASK_STEP_LIMIT', '任务达到轮数上限')
        state = copy.deepcopy(run.state)
        diagnostics = {}
        if action:
            known = {'candidate', 'candidate_file_id', 'task', 'context', 'name', 'content', 'file_id', 'skill_key', 'path',
                     'format', 'source', 'query', 'limit', 'action_id', 'target_length', 'title',
                     'section_action_ids', 'source_action_ids', 'instructions', 'target_characters'}
            tools = {*loop_tools.TOOL_PERMISSIONS, 'research', 'reviewer', 'reflect', ''}
            if run.request.get('_lark_skill'):
                tools.update({'lark_reference', 'lark_cli'})
                known.update({'argv', 'key', 'offset', 'days'})
            diagnostics = {'action': action.action,
                'name': action.name if action.name in tools else '<unregistered>',
                'argument_fields': sorted(set(action.arguments) & known),
                'unknown_argument_fields': len(set(action.arguments) - known),
                'content_characters': len(action.content),
                'candidate_characters': len(action.arguments['candidate']) if isinstance(action.arguments.get('candidate'), str) else None}
        state['observations'] = (state['observations'] + [{'rejected_action': code, 'message': message, 'action': diagnostics}])[-12:]
        run.state = state
        runs.event(db, run, 'action_rejected', {'code': code, 'message': message, 'action': diagnostics})


# 每次迭代先恢复尚未完成的真实动作，再让模型基于观察选择下一步。
async def execute(job, *, yield_at=None):
    yield_at = yield_at if yield_at is not None else job.get('_yield_at')
    if job.get('execution_class') == 'code_v3':
        from app.modules.agents.code_tasks import execute as execute_code
        return await execute_code(job, yield_at=yield_at)
    invalid = 0
    while True:
        snapshot = await asyncio.to_thread(runs.snapshot, job)
        action = snapshot['pending']
        selected = snapshot['request'].get('_selection', {})
        if (selected.get('action') == 'csv_statistics' and not action
                and not snapshot['request']['_sandbox_input'].get('sha256')):
            from app.modules.agents.sandbox_execution import prepare_digest
            await asyncio.to_thread(prepare_digest, job)
            continue
        if snapshot['state'].get('_explicit_denied'):
            raise ModelCallError('CAPABILITY_DENIED', '你已拒绝本次操作')
        if (not action and runs.close_reading_review_ready(snapshot['request'], snapshot['state'])
                and await asyncio.to_thread(runs.resume_close_reading_review, job)):
            return
        # 只在动作之间让出消费通道，避免把正在产生外部效果的步骤拆成两次执行。
        if not action and yield_at is not None and monotonic() >= yield_at:
            await asyncio.to_thread(runs.reschedule, job)
            return
        if (not action and selected.get('action') != 'csv_statistics' and snapshot['state'].get('approved_version')
                and snapshot['state']['approved_version'] == snapshot['state'].get('plan_version')):
            prepared = snapshot['state'].get('_attachments_prepared', [])
            unread = next((item for item in snapshot['request'].get('attachments', []) if item['id'] not in prepared), None)
            if unread:
                from app.modules.agents.loop_contracts import LoopAction
                await asyncio.to_thread(runs.apply_action, job, LoopAction(action='tool', name='read_file',
                    summary='读取本次附件：' + unread['name'][:120], arguments={'file_id': unread['id'],
                        **({'max_characters': 12000} if selected.get('action') in {'execute_skill', 'delegate'} else {})}))
                continue
        if action:
            # 从检查点恢复时先在事务内确认动作仍可执行；需要用户审批时退出本轮，不占用执行槽。
            if await asyncio.to_thread(runs.start_action, job) is None:
                return
            if action['arguments'].get('local_node_id') and not action['arguments'].get('file_id'):
                snapshot = await asyncio.to_thread(runs.snapshot, job)
                action = snapshot['pending']
            try:
                with execution_step('action_execution'):
                    result = await loop_tools.execute(job, snapshot, action)
            except ModelCallError as error:
                if action['name'] == 'csv_statistics' and error.code == 'SANDBOX_BUSY':
                    from app.modules.agents.sandbox_execution import delay_busy

                    if await asyncio.to_thread(delay_busy, job, action['id']):
                        return
                required_file = (snapshot['request'].get('require_attachment_reads') and action['name'] == 'read_file'
                                 and any(f['id'] == action['arguments'].get('file_id')
                                         for f in snapshot['request'].get('attachments', [])))
                from app.modules.skills import guided

                workflow = guided.bound(snapshot['request'])
                optional = workflow and action['name'] in guided.config(workflow)['optional_tool_keys']
                if (selected and not optional or required_file or snapshot['request'].get('handoff')
                        or error.code in {'INTEGRATION_REVOKED', 'LARK_OUTCOME_UNKNOWN', 'LARK_DENIED'}
                        or action['name'] == 'github_list_open_prs' and error.code == 'INTEGRATION_CHECK_FAILED'
                        or error.code in {'TASK_LEASE_LOST', 'TASK_ACCESS_REVOKED', 'TASK_FAILED',
                            'EXECUTION_POLICY_DENIED', 'EXECUTION_APPROVAL_REQUIRED', 'TASK_APPROVAL_REQUIRED',
                            'TEAM_REQUIRED_MEMBER_FAILED', 'EXPERT_RELEASE_REVOKED', 'SKILL_RELEASE_REVOKED'} | PUBLICATION_ERRORS):
                    raise
                status = await asyncio.to_thread(runs.finish_action, job, action['id'], {'code': error.code, 'error': error.message}, True)
            else:
                if result.get('model_metrics') and action['name'] != 'write_document_section':
                    await asyncio.to_thread(runs.record_model_metrics, job, result['model_metrics'],
                        'review' if action['kind'] == 'reflect' else 'delegation', f'action:{action["id"]}')
                if action['name'] == 'csv_statistics':
                    job['_sandbox_ack'] = result
                with execution_step('action_completion'):
                    status = await asyncio.to_thread(runs.finish_action, job, action['id'], result)
            if status in runs.TERMINAL:
                return
            continue
        if snapshot['rounds'] >= snapshot['round_limit']:
            raise ModelCallError('TASK_STEP_LIMIT', '任务达到轮数上限')
        from app.modules.skills import guided

        if guided.is_controlled_search(guided.bound(snapshot['request'])):
            status = await asyncio.to_thread(runs.advance_controlled_search, job)
            if status in runs.WAITING or status in runs.TERMINAL:
                return
            continue
        if selected and selected['action'] not in {'expert', 'skill_workflow'}:
            from app.modules.agents.turn_capabilities import direct_action
            status = await asyncio.to_thread(runs.apply_action, job, direct_action(snapshot))
            if status in runs.WAITING or status in runs.TERMINAL:
                return
            continue
        if snapshot['request'].get('handoff'):
            from app.modules.agents.knowledge_report import next_action
            status = await asyncio.to_thread(runs.apply_action, job, next_action(snapshot))
            if status in runs.WAITING or status in runs.TERMINAL:
                return
            continue
        if snapshot['state'].get('protocol_version', 1) >= 2:
            try:
                await asyncio.to_thread(loop_model.prepare_decision, snapshot)
            except ModelCallError:
                if snapshot.get('context_metrics'):
                    await asyncio.to_thread(runs.record_context, job, snapshot['context_metrics'])
                raise
            await asyncio.to_thread(runs.record_context, job, snapshot['context_metrics'])
            runtime = snapshot['state'].get('runtime', {})
            current = next((item for item in snapshot['state'].get('tasks', []) if item['id'] == runtime.get('current_task_id')), None)
            phase = runtime.get('phase', 'planning')
            message = ('正在推进：' + current['title']) if current and phase == 'executing' else {
                'planning': '正在核对目标并形成执行计划', 'reviewing': '正在核对实际成果与原验收要求',
                'executing': '正在根据已保存结果继续执行'}[phase]
            if runtime.get('research', {}).get('closed') and not snapshot['state'].get('artifacts'):
                message = '检索已结束，正在整理已有资料并形成文稿或说明缺口'
            await asyncio.to_thread(runs.progress, job, message, phase)
        else:
            await asyncio.to_thread(runs.progress, job, '正在根据目标、计划和已执行结果选择下一步', 'deciding')
        call_key = uuid4()
        role = 'planning' if not snapshot['state'].get('approved_version') else 'coordinator'
        original_context = snapshot.get('context_metrics')
        if '_deadline' in job:
            snapshot['_worker_deadline'] = job['_deadline']
        try:
            decision = await loop_model.decide(snapshot)
        finally:
            if snapshot.get('context_metrics') and snapshot['context_metrics'] != original_context:
                # 输出重试预留的额度发生变化，需要重新拟合输入。
                await asyncio.to_thread(runs.record_context, job, snapshot['context_metrics'])
            attempts = snapshot.get('_model_attempts') or ([snapshot['model_metrics']] if snapshot.get('model_metrics') else [])
            for index, metrics in enumerate(attempts):
                await asyncio.to_thread(runs.record_model_metrics, job, metrics, role, f'{call_key}:{index}')
        try:
            status = await asyncio.to_thread(runs.apply_action, job, decision)
            invalid = 0
        except ModelCallError as error:
            if error.code not in {'TASK_TOOL_ARGUMENTS', 'TASK_REFLECTION_ARGUMENTS', 'TASK_PLAN_REQUIRED', 'TASK_PLAN_CHANGED', 'TASK_REVIEW_REQUIRED', 'TASK_INVALID_ACTION', 'TASK_CLOSING_ACTION', 'TASK_RESEARCH_LIMIT', 'TASK_SYNTHESIS_REQUIRED', 'SKILL_OUTPUT_INVALID'}:
                raise
            invalid += 1
            await asyncio.to_thread(rejection, job, error.code, error.message, decision)
            if invalid >= 3:
                raise
            continue
        if status in runs.WAITING or status in runs.TERMINAL:
            return


# 单次领取最多运行配置时限，心跳检查使取消及时传播到模型和工具网络连接。
async def process_one(engine):
    job = await asyncio.to_thread(claim, engine)
    if not job:
        return False
    # 接管过期租约时保留原检查点，避免假设上一个进程的外部调用一定没有生效。
    if job['recovering']:
        code = await asyncio.to_thread(access.recovery_code, job, TaskRun)
        await asyncio.to_thread(runs.finish_error, job, code)
        return True
    if job['exhausted']:
        await asyncio.to_thread(runs.finish_error, job, 'TASK_WORKER_LOST')
        return True
    settings = get_settings()
    budget = min(900, settings.agent_run_timeout_seconds)
    reserve = min(budget * .7, max(2 * settings.agent_model_timeout_seconds,
                                   settings.agent_novelty_coordinator_timeout_seconds) + 30)
    job['_deadline'] = monotonic() + budget
    job['_yield_at'] = job['_deadline'] - reserve
    task = asyncio.create_task(execute(job))
    try:
        async with asyncio.timeout(budget):
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                if not task.done():
                    await access.bounded_renew(renew, job)
            await task
    except BaseException as error:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        code = error.code if isinstance(error, ModelCallError) else 'TASK_TIMEOUT' if isinstance(error, TimeoutError) else 'TASK_FAILED'
        details = error.details if isinstance(error, ModelCallError) else exception_details(error, 'task_execution')
        await asyncio.to_thread(runs.finish_error, job, code, details)
        log.info('Task execution stopped: run_id=%s code=%s', job['run_id'], code)
        if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
    if receipt := job.get('_sandbox_ack'):
        from app.modules.agents.sandbox_execution import ack_committed

        await ack_committed(job, receipt)
    return True
