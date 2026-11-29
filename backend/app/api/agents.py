"""文稿 Agent：持久运行、私有历史、可重放 SSE、取消和检查点重试。"""
import asyncio
from uuid import UUID
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from starlette.exceptions import HTTPException
from app.api.deps import CTX, DB, require
from app.integrations.cache import cache
from app.integrations.document_export import export_ready
from app.models.agents import AgentRun
from app.models.entities import ModelConfig
from app.modules.agents.contracts import AgentRunRequest
from app.modules.agents.manuscript.contracts import KINDS, VERSION_ID, ManuscriptRequest
from app.modules.agents.service import load_events, service
from app.services import definition_catalog as definitions
from app.modules.base import Capability, ExecutionScope
from app.services import agent_runs as runs
from app.services.audit import audit
from app.services.worker_status import executor_worker_online
from app.modules.agents.registry import EXECUTOR_SPECS, stage_label
from app.modules.academic.catalog import TASKS, ROLES

router = APIRouter(prefix='/agents', tags=['文稿生成 Agent'])


# 将已注册的执行器及其版本和阶段名称整理为管理页面可选的目录。
@router.get('/executors')
def executors(ctx: CTX):
    require(ctx, 'agents:use')
    names = {value['executor']: value['name'] for value in TASKS.values()}
    names['workbuddy'] = '通用导入专家'
    return {'items': [{'key': spec.key, 'name': names.get(spec.key, '通用文稿'), 'version': spec.version,
        'required_skills': [ROLES[key][0] for key in spec.skill_keys] if spec.skill_keys else [stage_label(stage) for stage in spec.skill_stages]}
        for spec in EXECUTOR_SPECS.values()]}


# 把认证上下文转换为 Agent 执行作用域，组织和成员身份不取自请求正文。
def scope(ctx, request):
    require(ctx, 'agents:use')
    return ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, request.state.request_id, frozenset(ctx.permissions), ctx.session.id)


# 校验文稿执行所需权限；拥有目录访问权不代表允许创建文件和运行流程。
def writer(ctx):
    for permission in runs.NEEDED:
        require(ctx, permission)


# 返回已注册 Agent 的能力状态，区分已实现能力与预留入口。
@router.get('/capabilities', response_model=Capability)
def capabilities(ctx: CTX):
    require(ctx, 'agents:use')
    return Capability(module='agent', available=True, status='available')


# 提供当前成员可用的文稿模型和默认选择，返回数据不包含连接密钥。
@router.get('/manuscript/options')
def options(db: DB, ctx: CTX, agent_key: str = Query('manuscript', pattern=r'^[a-z][a-z0-9_-]{1,63}$')):
    require(ctx, 'agents:use')
    definition = definitions.by_key(db, ctx.org_id, agent_key, enabled=False)
    models = db.scalars(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id, ModelConfig.model_type == 'chat',
        ModelConfig.is_enabled).order_by(ModelConfig.is_default.desc(), ModelConfig.name))
    online = executor_worker_online(cache, definition.executor_key)
    enabled = definitions.executable(definition, definitions.linked(db, definition), ctx.permissions)
    return {'agent_version_id': VERSION_ID if agent_key == 'manuscript' else definition.id,
        'workspace_path': EXECUTOR_SPECS[definition.executor_key].workspace_path,
        'executor_key': definition.executor_key,
        'agent_key': definition.key, 'agent_name': definition.name, 'agent_enabled': enabled, 'version': definition.version,
        'models': [{'id': m.id, 'name': m.name, 'provider': m.provider, 'is_default': m.is_default, 'max_tokens': m.max_tokens} for m in models],
        'kinds': [{'value': k, 'label': v} for k, v in KINDS.items()], 'worker_online': online,
        'export_ready': export_ready(), 'can_create': enabled and
            ({'chat:use', 'agents:use'} if definition.executor_key == 'workbuddy' else runs.NEEDED).issubset(ctx.permissions)}


# 读取当前组织可见且可执行的专家卡片，目录过滤不替代运行时复核。
@router.get('/catalog')
def catalog(db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    return {'items': definitions.catalog(db, ctx)}


# 验证文稿权限并通过服务创建持久任务，接口返回运行信息而非等待模型完成。
@router.post('/manuscript/runs', status_code=201)
def manuscript(body: ManuscriptRequest, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = runs.create(db, ctx, body)
    audit(db, ctx, request, 'agent.run.requested', 'agent_run', row.id, {'agent_key': row.agent_key})
    return runs.public(db, row)


# 从通用 Agent 请求创建持久运行，实际执行器由服务端定义解析。
@router.post('/runs')
async def create_run(body: AgentRunRequest, request: Request, ctx: CTX):
    writer(ctx)
    return await service.create_run(scope(ctx, request), body)


# 按当前组织和所有者分页查询 Agent 运行，可进一步限定所属会话。
@router.get('/runs')
def history(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), conversation_id: UUID | None = None):
    require(ctx, 'agents:use')
    query = select(AgentRun).where(AgentRun.org_id == ctx.org_id, AgentRun.owner_id == ctx.member.id)
    if conversation_id:
        require(ctx, 'chat:use')
        from app.api.chat import own_conversation
        own_conversation(db, ctx, conversation_id)
        query = query.where(AgentRun.conversation_id == conversation_id)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return {'items': [runs.public(db, r, detail=bool(conversation_id)) for r in items], 'total': total, 'page': page, 'page_size': page_size}


# 读取本人运行的检查点、阶段及产物，禁止跨成员获取运行详情。
@router.get('/runs/{run_id}')
def detail(run_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    return runs.public(db, runs.own(db, ctx.org_id, ctx.member.id, run_id))


# 为本人的运行请求持久取消；已运行阶段在安全检查点停止。
@router.post('/runs/{run_id}/cancel')
def cancel(run_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    row = runs.cancel(db, ctx, run_id)
    audit(db, ctx, request, 'agent.run.cancel_requested', 'agent_run', run_id)
    return runs.public(db, row)


# 重试本人未完成的运行，复用已有检查点并重新验证执行条件。
@router.post('/runs/{run_id}/retry')
def retry(run_id: UUID, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = runs.retry(db, ctx, run_id)
    audit(db, ctx, request, 'agent.run.retry_requested', 'agent_run', run_id)
    return runs.public(db, row)


# 建立带权限校验的事件流，使用事件序号恢复进度而非重复创建任务。
@router.get('/runs/{run_id}/events')
async def events(run_id: UUID, request: Request, ctx: CTX, after_sequence: int = Query(0, ge=0)):
    context = scope(ctx, request)
    await asyncio.to_thread(load_events, context, run_id, after_sequence, ctx.session.id)
    # 逐帧转发服务端持久事件；响应连接结束不删除后台运行。
    async def stream():
        try:
            async for item in service.events(context, run_id, after_sequence, ctx.session.id):
                if await request.is_disconnected():
                    return
                yield ': heartbeat\n\n' if item is None else 'data: ' + item.model_dump_json() + '\n\n'
        except HTTPException:
            yield 'data: {"type":"error","data":{"message":"登录或访问权限已失效"}}\n\n'
    return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
