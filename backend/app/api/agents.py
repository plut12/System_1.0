"""文稿 Agent：持久运行、私有历史、可重放 SSE、取消和检查点重试。"""
import asyncio
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func, select
from starlette.exceptions import HTTPException
from pydantic import BaseModel, ConfigDict
from app.api.deps import CTX, DB, require
from app.core.errors import fail
from app.integrations.cache import cache
from app.integrations.document_export import export_ready
from app.models.agents import AgentRun
from app.models.catalog import Agent
from app.models.entities import Conversation, ModelConfig
from app.modules.agents.contracts import AgentRunRequest
from app.modules.agents.manuscript.contracts import KINDS, VERSION_ID, ManuscriptRequest
from app.modules.agents.service import load_events, service
from app.services import definition_catalog as definitions
from app.services import expert_releases as releases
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
    names['workbuddy'] = '通用专家'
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
def options(db: DB, ctx: CTX, agent_key: str = Query('manuscript', pattern=r'^[a-z][a-z0-9_-]{1,63}$'),
            conversation_id: UUID | None = None):
    require(ctx, 'agents:use')
    release = None
    if conversation_id:
        from app.api.chat import own_conversation
        conversation: Conversation = own_conversation(db, ctx, conversation_id)
        if conversation.agent_key != agent_key:
            fail(404, 'NOT_FOUND', '会话未绑定该专家')
        if conversation.expert_release_id:
            definition = db.scalar(select(Agent).where(Agent.org_id == ctx.org_id, Agent.key == agent_key))
            release = releases.own(db, definition, conversation.expert_release_id)
    if release is None:
        definition = definitions.by_key(db, ctx.org_id, agent_key, enabled=False, include_retired=True)
    retired = definitions.retired_builtin(definition)
    models = db.scalars(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id, ModelConfig.model_type == 'chat',
        ModelConfig.is_enabled).order_by(ModelConfig.is_default.desc(), ModelConfig.name))
    executor = definition.executor_key if release is None else release.snapshot['profile']['executor_key']
    online = executor_worker_online(cache, executor)
    blocked = None
    if release:
        from app.integrations.models import ModelCallError
        try:
            releases.checked_profile(db, definition, release, ctx.permissions)
        except ModelCallError as error:
            blocked = error.message
        enabled = not blocked
    else:
        enabled = definitions.executable(definition, definitions.linked(db, definition), ctx.permissions)
    return {'agent_version_id': VERSION_ID if agent_key == 'manuscript' else definition.id,
        'workspace_path': EXECUTOR_SPECS[executor].workspace_path,
        'executor_key': executor,
        'agent_key': definition.key, 'agent_name': release.snapshot['card']['name'] if release else definition.name,
        'agent_enabled': enabled, 'agent_retired': retired, 'blocked_reason': blocked,
        'version': release.definition_revision if release else definition.version,
        **({'expert': releases.summary(release), 'examples': release.snapshot['card']['examples'],
            'current_release_id': definition.published_release_id} if release else {}),
        'models': [{'id': m.id, 'name': m.name, 'provider': m.provider, 'is_default': m.is_default, 'max_tokens': m.max_tokens} for m in models],
        'kinds': [{'value': k, 'label': v} for k, v in KINDS.items()], 'worker_online': online,
        'export_ready': export_ready(), 'can_create': enabled and
            ({'chat:use', 'agents:use'} if executor == 'workbuddy' else runs.NEEDED).issubset(ctx.permissions)}


# 读取当前组织可见且可执行的专家卡片，目录过滤不替代运行时复核。
@router.get('/catalog')
def catalog(db: DB, ctx: CTX, q: str = Query('', max_length=200), category: str | None = Query(None, max_length=64),
            expert_type: Literal['agent', 'team'] | None = None):
    require(ctx, 'agents:use')
    needle = q.strip().casefold()
    return {'items': [card for card in definitions.catalog(db, ctx)
                      if (not category or card['category'] == category)
                      and (not expert_type or card.get('expert_type', 'agent') == expert_type)
                      and needle in ' '.join([card['key'], card['name'], card['description'], *card['tags'],
                                             card.get('presentation', {}).get('description', ''),
                                             card.get('presentation', {}).get('alias', '')]).casefold()]}


@router.get('/catalog/{agent_key}')
def catalog_detail(agent_key: str, db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    cards = definitions.catalog(db, ctx, agent_key=agent_key)
    if cards:
        return cards[0]
    fail(404, 'NOT_FOUND', '专家不存在或不可发现')


@router.get('/catalog/{agent_key}/avatar')
def catalog_avatar(agent_key: str, db: DB, ctx: CTX, release_id: UUID | None = None):
    from app.modules.workbuddy.packages import avatar_path, avatar_png
    card = catalog_detail(agent_key, db, ctx)
    if release_id is not None and card.get('release_id') != str(release_id):
        fail(404, 'NOT_FOUND', '该专家版本不可发现')
    row = db.get(Agent, UUID(str(card['id'])))
    release = releases.own(db, row, UUID(card['release_id'])) if card.get('release_id') else None
    package = definitions.catalog_package(db, row, release)
    path = avatar_path(package.manifest) if package else None
    if path and (picture := avatar_png(package.archive_data, path)):
        return Response(picture, media_type='image/png', headers={
            'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
    fail(404, 'NOT_FOUND', '专家没有可用头像')


class PrepareExpert(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_release_id: UUID | None = None
    invocation: Literal['conversation', 'turn'] = 'conversation'
    project_workspace_id: UUID | None = None
    model_config_id: UUID | None = None


@router.post('/{agent_key}/prepare')
def prepare_expert(agent_key: str, body: PrepareExpert, db: DB, ctx: CTX):
    from app.api.chat import usable_model
    from app.services.project_workspaces import get_space
    require(ctx, 'agents:use')
    require(ctx, 'chat:use')
    definition = definitions.by_key(db, ctx.org_id, agent_key)
    if body.project_workspace_id:
        get_space(db, ctx.org_id, ctx.member.id, body.project_workspace_id, active=True)
    usable_model(db, ctx, body.model_config_id)
    release, _ = releases.launch(db, ctx, definition, body.expected_release_id)
    if body.invocation == 'turn' and (reason := definitions.turn_unavailable_reason(definition, ctx.permissions)):
        fail(403, 'FORBIDDEN', reason)
    online = executor_worker_online(cache, definition.executor_key)
    return {'agent_id': definition.id, 'release_id': release.id if release else None, 'launchable': True,
            'blockers': [], 'warnings': [] if online else [{'code': 'WORKER_OFFLINE', 'label': '执行器暂未联机，仍可准备草稿'}],
            'runtime_kind': 'task' if definition.executor_key == 'workbuddy' else
                ('academic' if definition.executor_key.startswith('academic_') else 'manuscript')}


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
