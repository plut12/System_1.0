"""在父任务租约内派发有依赖的持久成员文本任务。"""
import asyncio
from datetime import UTC, datetime
from functools import cache
import json
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import func, select
from typing import Annotated

from app.core.db import SessionFactory
from app.integrations.models import ModelCallError
from app.models.tasks import TaskMemberRun
from app.modules.agents import team_response
from app.modules.agents.loop_contracts import Strict
from app.services import definition_catalog, expert_releases

TOOL = 'delegate_team'
MAX_PER_RUN = 12
MAX_PARALLEL = 2
MAX_ATTEMPTS = 2
MAX_OUTPUT_TOKENS = 1200
MAX_OUTPUT_CHARACTERS = 2400
StepKey = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_-]{0,31}$')]


class MemberStep(Strict):
    id: StepKey
    member_key: str = Field(min_length=2, max_length=64)
    task: str = Field(min_length=1, max_length=2000, pattern=r'\S')
    context: str = Field(default='', max_length=6000)
    after: list[StepKey] = Field(default_factory=list, max_length=4)
    required: bool = True


class TeamDispatch(Strict):
    jobs: list[MemberStep] = Field(min_length=1, max_length=6)

    @model_validator(mode='after')
    def acyclic(self):
        waiting = {step.id: set(step.after) for step in self.jobs}
        if len(waiting) != len(self.jobs) or any(
                len(step.after) != len(waiting[step.id]) or set(step.after) - waiting.keys() for step in self.jobs):
            raise ValueError('成员任务标识和依赖必须唯一并且属于本批次')
        done = set()
        while waiting:
            ready = {key for key, dependencies in waiting.items() if dependencies <= done}
            if not ready:
                raise ValueError('团队任务依赖存在循环')
            done.update(ready)
            for key in ready:
                waiting.pop(key)
        return self


def enabled(profile: dict | None) -> bool:
    return bool(profile and profile.get('expert_release') and profile.get('team_execution') == 'parallel')


def validate(db, run, arguments: dict, allowed: set[str]) -> dict:
    profile = run.request.get('_expert')
    if not enabled(profile) or 'agents:use' not in allowed:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '当前专家发布版未启用受控并行委派')
    request = TeamDispatch.model_validate(arguments)
    existing = db.scalar(select(func.count()).select_from(TaskMemberRun).where(TaskMemberRun.run_id == run.id))
    if existing + len(request.jobs) > MAX_PER_RUN:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '本次运行最多派发 12 个团队成员任务')
    members = {item['key']: item for item in expert_releases.team_members(profile)}
    chosen = {}
    for key in {item.member_key for item in request.jobs}:
        if key not in members:
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '只能选择当前发布版本声明的成员')
        role = expert_releases.member_profile(profile, members[key])
        definition_catalog.check_snapshot(db, run.org_id, role, allowed)
        chosen[key] = role
    return {**request.model_dump(mode='json'), '_roles': chosen}


def register(db, run, action) -> None:
    for step in action.arguments['jobs']:
        role = action.arguments['_roles'][step['member_key']]
        pinned = role.get('expert_release', {}).get('release_id')
        db.add(TaskMemberRun(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id, action_id=action.id,
            step_key=step['id'], member_key=step['member_key'], member_name=role['name'],
            member_release_id=UUID(pinned) if pinned else None, dependencies=step['after'], required=step['required']))


def public(row: TaskMemberRun) -> dict:
    return {'id': str(row.id), 'action_id': str(row.action_id), 'step_key': row.step_key,
            'member_key': row.member_key, 'member_name': row.member_name,
            'member_release_id': str(row.member_release_id) if row.member_release_id else None,
            'after': row.dependencies, 'required': row.required, 'status': row.status, 'attempts': row.attempts,
            'error_code': row.error_code}


def coordinator_result(result: dict) -> dict:
    if 'members' not in result:
        return result
    members = []
    limit = team_response.COORDINATOR_CHARS
    for row in result['members']:
        output = row['output'] or ''
        members.append({key: row[key] for key in (
            'id', 'step_key', 'member_key', 'after', 'required', 'status', 'error_code'
        )} | {'output': output[:limit], 'excerpt_only': len(output) > limit})
    return {'members': members, 'execution_mode': result['execution_mode']}


def _rows(db, run, action_id=None) -> list[TaskMemberRun]:
    query = select(TaskMemberRun).where(TaskMemberRun.org_id == run.org_id, TaskMemberRun.owner_id == run.owner_id,
                                       TaskMemberRun.run_id == run.id)
    if action_id is not None:
        query = query.where(TaskMemberRun.action_id == action_id)
    return list(db.scalars(query.order_by(TaskMemberRun.created_at, TaskMemberRun.step_key)))


def summaries(db, run) -> list[dict]:
    return [public(row) for row in _rows(db, run)]


def _change(db, run, row, status, code=None, *, message=None) -> None:
    from app.services.task_runs import event
    if status == 'running':
        row.started_at = datetime.now(UTC)
        row.attempts += 1
    row.status, row.error_code = status, code
    row.finished_at = None if status in {'queued', 'running'} else datetime.now(UTC)
    event(db, run, 'team_member_changed', {'member': public(row),
        'message': f'{row.member_name} · ' + (message or {'queued': '排队', 'running': '正在执行', 'completed': '已完成',
            'failed': '失败', 'blocked': '依赖未完成', 'cancelled': '已取消'}[status])})


def stop(db, run, status, code, *, action_id=None) -> None:
    if not enabled(run.request.get('_expert')):
        return
    for row in _rows(db, run, action_id):
        if row.status in {'queued', 'running'}:
            _change(db, run, row, status, code)


def resume(db, run, action_id: UUID) -> None:
    for row in _rows(db, run, action_id):
        if row.status in {'blocked', 'failed'} and row.attempts < MAX_ATTEMPTS:
            _change(db, run, row, 'queued')


def retry_possible(members: list[dict], action_id: str | None) -> bool:
    indexed = {row['step_key']: row for row in members if row['action_id'] == action_id}

    @cache
    def reachable(key):
        row = indexed[key]
        return row['status'] == 'completed' or (
            row['status'] != 'cancelled' and row['attempts'] < MAX_ATTEMPTS
            and all(reachable(parent) for parent in row['after']))

    return all(reachable(key) for key, row in indexed.items() if row['required'])


def _wave(job: dict, action_id: UUID) -> tuple[list[dict], list[dict]]:
    from app.modules.agents.document_workspace import operation
    with SessionFactory.begin() as db:
        run, action = operation(db, job, action_id)
        rows = _rows(db, run, action.id)
        indexed = {row.step_key: row for row in rows}
        if set(indexed) != {step['id'] for step in action.arguments['jobs']}:
            raise ModelCallError('TASK_ACTION_CHANGED', '团队成员检查点不完整')
        ready = []
        for step in action.arguments['jobs']:
            row = indexed[step['id']]
            if row.status != 'queued':
                continue
            parents = [indexed[key] for key in row.dependencies]
            if any(item.status in {'failed', 'blocked', 'cancelled'} for item in parents):
                _change(db, run, row, 'blocked', 'TEAM_DEPENDENCY_FAILED')
            elif len(ready) < MAX_PARALLEL and all(item.status == 'completed' for item in parents):
                _change(db, run, row, 'running')
                evidence = [{'id': item.step_key, 'member': item.member_key, 'output': item.output} for item in parents]
                ready.append({'id': row.id, 'role': action.arguments['_roles'][row.member_key], 'task': step['task'],
                              'context': json.dumps({'provided_context': step['context'], 'dependency_results': evidence},
                                                    ensure_ascii=False)})
        if ready:
            return ready, []
        if any(row.status in {'queued', 'running'} for row in rows):
            # 依赖顺序可能与声明顺序不同。传播已阻断节点直到所有剩余节点均有确定结果。
            while queued := [row for row in rows if row.status == 'queued']:
                blocked = [row for row in queued if any(indexed[key].status == 'blocked' for key in row.dependencies)]
                if not blocked:
                    break
                for row in blocked:
                    _change(db, run, row, 'blocked', 'TEAM_DEPENDENCY_FAILED')
            if any(row.status in {'queued', 'running'} for row in rows):
                raise ModelCallError('TASK_ACTION_CHANGED', '没有可继续领取的团队成员任务')
        return [], [{**public(row), 'output': row.output} for row in rows]


def _check_member(db, run, role):
    from app.services.agent_runs import permissions
    definition_catalog.check_snapshot(db, run.org_id, role, permissions(db, run.org_id, run.owner_id))


def _authorize_member(job, action_id, item):
    from app.modules.agents.document_workspace import operation
    with SessionFactory.begin() as db:
        run, _ = operation(db, job, action_id)
        _check_member(db, run, item['role'])


def _finish(job, action_id, item, result=None, code=None, *, limit=None) -> bool:
    """在原有成员尝试额度内处理超长短评。只有完整合规的结果才能进入依赖。"""
    from app.modules.agents.document_workspace import operation
    from app.services.task_runs import _record_model_metrics
    with SessionFactory.begin() as db:
        run, action = operation(db, job, action_id)
        row = db.get(TaskMemberRun, item['id'])
        if not row or row.action_id != action.id or row.status != 'running':
            raise ModelCallError('TASK_ACTION_CHANGED', '团队成员任务已改变')
        if result is not None:
            _check_member(db, run, item['role'])
            size = len(result['content'])
            too_long = limit is not None and size > limit
            metrics = result.get('model_metrics')
            if too_long:
                metrics = {**(metrics or {}), 'outcome': 'failed', 'received_characters': size}
            _record_model_metrics(db, run, metrics, 'delegation', f'member:{row.id}:{row.attempts}')
            if too_long:
                if row.attempts < MAX_ATTEMPTS:
                    _change(db, run, row, 'running', message=f'短评超过 {limit} 字，重新核对原材料')
                    return True
                code = 'TASK_OUTPUT_TOO_LARGE'
            else:
                row.output = result['content']
        _change(db, run, row, 'failed' if code else 'completed', code)
        return False


async def execute(job, snapshot, action):
    from app.modules.agents.loop_model import text_call
    from app.modules.workbuddy.runtime import child_instructions

    limit = team_response.member_limit(snapshot.get('request', {}))

    async def member(item):
        try:
            base = child_instructions(item['role'])
            previous_size = None
            while True:
                await asyncio.to_thread(_authorize_member, job, action['id'], item)
                instruction = (team_response.comment_instruction(base, limit, previous_size=previous_size)
                               if limit is not None else base)
                result = await text_call(snapshot, instruction, item['task'], item['context'],
                                         output_tokens=MAX_OUTPUT_TOKENS, max_characters=MAX_OUTPUT_CHARACTERS)
                if not await asyncio.to_thread(_finish, job, action['id'], item, result, limit=limit):
                    break
                previous_size = len(result['content'])
        except ModelCallError as error:
            await asyncio.to_thread(_finish, job, action['id'], item, code=error.code)

    while True:
        ready, results = await asyncio.to_thread(_wave, job, action['id'])
        if not ready:
            if any(item['required'] and item['status'] != 'completed' for item in results):
                raise ModelCallError('TEAM_REQUIRED_MEMBER_FAILED', '必要成员任务未完成，已保留成功成员的检查点')
            return {'members': results, 'execution_mode': 'parallel_team'}
        tasks = [asyncio.create_task(member(item)) for item in ready]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
