"""自规划执行的创建、检查点恢复、取消与真实运行记录。"""
from uuid import UUID

from fastapi import APIRouter, Request

from app.api.deps import CTX, DB, require
from app.modules.agents.loop_contracts import TaskCreate, TaskResponse
from app.services import task_runs as runs, evidence_handoffs
from app.services.audit import audit

router = APIRouter(tags=['规划执行'])


# 按交接目标将已选问答引文提交给规划任务或学术项目，并审计创建结果。
@router.post('/conversations/{source_id}/handoffs', status_code=201)
def handoff(source_id: UUID, body: evidence_handoffs.HandoffIn | evidence_handoffs.AcademicHandoffIn, request: Request, db: DB, ctx: CTX):
    if body.target == 'academic':
        project = evidence_handoffs.create_academic(db, ctx, source_id, body)
        audit(db, ctx, request, 'academic.handoff', 'writing_project', project.id)
        return {'conversation_id': project.conversation_id, 'project_id': project.id}
    run = evidence_handoffs.create(db, ctx, source_id, body)
    audit(db, ctx, request, 'task.handoff', 'task_run', run.id)
    return {'conversation_id': run.conversation_id, 'run_id': run.id,
            'sources': len(run.request['handoff']['refs'])}


# 根据原会话和幂等请求标识恢复交接结果，返回前重新检查知识来源的访问权限。
@router.get('/conversations/{source_id}/handoffs/{request_id}')
def recover_handoff(source_id: UUID, request_id: UUID, db: DB, ctx: CTX):
    from sqlalchemy import select
    from app.models.tasks import TaskRun
    from app.core.errors import fail
    from app.services.knowledge_access import guard_dependencies
    require(ctx, 'chat:use')
    run = db.scalar(select(TaskRun).where(TaskRun.org_id == ctx.org_id, TaskRun.owner_id == ctx.member.id,
        TaskRun.client_request_id == request_id))
    if not run:
        recovered = evidence_handoffs.recover_academic(db, ctx, source_id, request_id)
        if recovered:
            return recovered
    if not run or run.request.get('handoff', {}).get('source_id') != str(source_id):
        fail(404, 'HANDOFF_NOT_FOUND', '尚未找到这次交接')
    guard_dependencies(db, run.request['knowledge_dependencies'])
    return {'conversation_id': run.conversation_id, 'run_id': run.id}


# 创建幂等后台任务，返回检查点索引；不会阻塞 HTTP 等待模型或人工回应。
@router.post('/conversations/{conversation_id}/task-runs', status_code=201)
def create(conversation_id: UUID, body: TaskCreate, request: Request, db: DB, ctx: CTX):
    row = runs.create(db, ctx, conversation_id, body)
    audit(db, ctx, request, 'task.create', 'task_run', row.id)
    return runs.public(db, row)


# 恢复本人运行及真实工具记录，不允许访问其他成员或组织的任务。
@router.get('/task-runs/{run_id}/evidence')
def report_evidence(run_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    require(ctx, 'rag:read')
    run = runs.own(db, ctx.org_id, ctx.member.id, run_id)
    return evidence_handoffs.originals(db, run)


# 验证任务读取权限与所有者，返回可公开的运行和进度。
@router.get('/task-runs/{run_id}')
def get(run_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    return runs.public(db, runs.own(db, ctx.org_id, ctx.member.id, run_id))


# 提交回答、计划确认或当前工具许可；检查点版本阻止重复点击和过期确认。
@router.post('/task-runs/{run_id}/respond')
def respond(run_id: UUID, body: TaskResponse, request: Request, db: DB, ctx: CTX):
    row = runs.respond(db, ctx, run_id, body)
    audit(db, ctx, request, 'task.respond', 'task_run', row.id, {'decision': body.decision, 'revision': body.revision})
    return runs.public(db, row)


# 取消当前后台任务，既可停止模型调用，也可结束等待用户的任务。
@router.post('/task-runs/{run_id}/cancel')
def cancel(run_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    row = runs.cancel(db, ctx, run_id)
    audit(db, ctx, request, 'task.cancel', 'task_run', row.id)
    if row.request.get('_integration') or row.request.get('_connector_grant'):
        return {'id': row.id, 'conversation_id': row.conversation_id, 'status': row.status,
                'revision': row.revision, 'event_sequence': row.event_sequence,
                'state': {'tasks': [], 'artifacts': []}, 'actions': [], 'events': []}
    if row.request.get('handoff'):
        from app.services.knowledge_access import dependencies_allowed
        deps = row.request['knowledge_dependencies']
        if not dependencies_allowed(db, deps) or not dependencies_allowed(db, deps, 'doc.export'):
            # 即使调用者已无权查看产物，取消操作仍须提交。
            return {'id': row.id, 'conversation_id': row.conversation_id, 'status': row.status,
                    'revision': row.revision, 'event_sequence': row.event_sequence,
                    'state': {'tasks': [], 'artifacts': []}, 'actions': [], 'events': []}
    return runs.public(db, row)


# 对失败运行显式重试，保留已有检查点并重新校验模型及权限。
@router.post('/task-runs/{run_id}/retry')
def retry(run_id: UUID, request: Request, db: DB, ctx: CTX):
    row = runs.retry(db, ctx, run_id)
    audit(db, ctx, request, 'task.retry', 'task_run', row.id)
    return runs.public(db, row)


@router.post('/task-runs/{run_id}/sandbox/reconcile')
async def reconcile_sandbox(run_id: UUID, ctx: CTX, db: DB):
    from app.modules.agents.sandbox_execution import reconcile

    require(ctx, 'chat:use')
    org, owner = ctx.org_id, ctx.member.id
    if '_code' in runs.own(db, org, owner, run_id).request:
        from app.modules.agents.code_transfer import reconcile as reconcile_code
        db.rollback()
        return await reconcile_code(org, owner, run_id)
    db.rollback()
    return await reconcile(org, owner, run_id)


@router.get('/task-runs/{run_id}/code/scripts/{version}')
def code_version(run_id: UUID, version: int, ctx: CTX, db: DB):
    from app.modules.agents.code_tasks import script_for_owner
    require(ctx, 'chat:use')
    from fastapi.responses import JSONResponse
    payload = script_for_owner(db, runs.own(db, ctx.org_id, ctx.member.id, run_id), ctx, version)
    return JSONResponse(payload, headers={'Cache-Control':'private, no-store'})
