# 管理个人会话、模型和权限偏好，处理消息提交、流式回答及历史查询。
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from anyio import from_thread
from fastapi import APIRouter, Query, Request
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask
from sqlalchemy import func, select, text

from app.api.deps import CTX, DB, require
from app.core.errors import fail
from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.integrations.models import ModelConnection
from app.models.catalog import Agent
from app.models.entities import Conversation, FileAsset, Message, MessageAttachment, ModelConfig
from app.schemas import ChatRunIn, ConversationCreate, ConversationIn, ConversationModelIn, ConversationModeIn, ConversationSkillIn, MessageIn, MessageFeedbackIn
from app.services.audit import audit
from app.services.context_builder import validate_question
from app.services.personal_memory import conversation_state
from app.services.chat_runs import acquire_run, public_message, public_details, release_run, request_cancel, start_run, run_is_active
from app.services import ask_files, chat_modes, chat_skills, skill_market
from app.services import message_feedback
from app.schemas import PromptEnhanceIn
from app.services import prompt_enhancement
from app.models.tasks import TaskRun
from app.schemas import ConversationKnowledgeIn
from app.modules.base import ExecutionScope
from app.modules.agents.registry import ACADEMIC_AGENT_KEYS
from app.modules.rag import catalog as knowledge
from app.models.knowledge import KnowledgeBase
from app.services.authorization import fresh_actor
from app.services import conversation_activity
from app.services import execution_policy
from app.services import conversation_workspaces, project_workspaces
from app.models.workspaces import ProjectWorkspace
from pydantic import BaseModel, ConfigDict, Field
from typing import Annotated, Literal

router = APIRouter(prefix="/conversations", tags=["会话"])


# 人工等待也属于活动任务，不能依据消息创建时间把它当作过期问答修改绑定。
def no_active_task(db, ctx, conversation_id):
    if db.scalar(select(TaskRun.id).where(TaskRun.org_id == ctx.org_id, TaskRun.owner_id == ctx.member.id,
            TaskRun.conversation_id == conversation_id, TaskRun.status.in_(['queued', 'running', 'waiting_input', 'waiting_plan', 'waiting_tool'])).limit(1)):
        fail(409, 'TASK_RUNNING', '请先完成或停止当前规划任务，再修改会话设置')


# 查询本组织当前成员的未归档会话，不把组织级 RLS 当作个人归属校验。
def own_conversation(db, ctx, conversation_id):
    item = db.scalar(select(Conversation).where(Conversation.id == conversation_id,
        Conversation.org_id == ctx.org_id, Conversation.owner_id == ctx.member.id,
        Conversation.archived_at.is_(None)))
    if not item:
        fail(404, "NOT_FOUND", "会话不存在")
    return item


# 返回会话选择与时间等公开元数据，不包含模型密钥或消息正文。
def conversation_dict(item, workspace=None):
    return {"id": item.id, "title": item.title, "created_at": item.created_at, "updated_at": item.updated_at,
            "model_config_id": item.model_config_id, 'agent_key': item.agent_key, 'skill_id': item.skill_id,
            'skill_release_id': item.skill_release_id,
            'chat_mode': item.chat_mode, 'knowledge_base_ids': item.knowledge_base_ids, 'expert_release_id': item.expert_release_id,
            'permission_mode': item.permission_mode, 'permission_revision': item.permission_revision,
            'project_workspace_id': item.project_workspace_id, 'workspace_revision': item.workspace_revision,
            'project_workspace_name': workspace.name if workspace else None,
            'project_workspace_archived': bool(workspace and workspace.archived_at)}


class WorkspaceBindingIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    project_workspace_id: UUID | None
    expected_workspace_revision: int = Field(ge=0, strict=True)
    artifact_ids: list[UUID] = Field(default_factory=list, max_length=100)


def conversation_with_workspace(db, item):
    space = db.get(ProjectWorkspace, item.project_workspace_id) if item.project_workspace_id else None
    payload = conversation_dict(item, space)
    if item.expert_release_id:
        from app.models.catalog import ExpertRelease
        from app.services.expert_releases import summary
        payload['expert'] = summary(db.get(ExpertRelease, item.expert_release_id))
    return payload


class PermissionModeIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    permission_mode: Literal['default', 'full_access']
    expected_permission_revision: int = Field(ge=0, strict=True)
    acknowledged: bool = Field(default=False, strict=True)


class OrganizationPolicyIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=1, strict=True)
    policy: execution_policy.OrganizationPolicy


# 读取当前组织的执行策略和修订号，供客户端在保存时检查并发修改。
@router.get('/execution-policy')
def get_execution_policy(db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'roles:manage', shared=True)
    org, policy = execution_policy.org_policy(db, ctx.org_id)
    return {'revision': org.execution_policy_revision, 'policy': policy.model_dump()}


# 核对操作者与预期修订号，再保存组织策略和审计信息。
@router.patch('/execution-policy')
def set_execution_policy(body: OrganizationPolicyIn, request: Request, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'roles:manage')
    org, _ = execution_policy.org_policy(db, ctx.org_id)
    if body.expected_revision != org.execution_policy_revision:
        fail(409, 'EXECUTION_POLICY_CHANGED', '组织策略已更新，请刷新')
    org.execution_policy = body.policy.model_dump()
    org.execution_policy_revision += 1
    audit(db, ctx, request, 'execution.policy.update', 'organization', org.id,
          {'revision': org.execution_policy_revision, 'policy': org.execution_policy})
    return {'revision': org.execution_policy_revision, 'policy': org.execution_policy}


@router.get('/permission-options')
def permission_options(db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    return execution_policy.choices(db, ctx.org_id, ctx.permissions)


# 返回当前个人会话的权限模式、修订号，以及该用户实际可选的模式。
@router.get('/{conversation_id}/permission-mode')
def permission_mode(conversation_id: UUID, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    conversation = own_conversation(db, ctx, conversation_id)
    return {'permission_mode': conversation.permission_mode, 'permission_revision': conversation.permission_revision,
            **execution_policy.choices(db, ctx.org_id, ctx.permissions)}


# 调用策略服务切换会话权限模式，成功后审计并返回新的修订号。
@router.patch('/{conversation_id}/permission-mode')
def change_permission_mode(conversation_id: UUID, body: PermissionModeIn, request: Request, db: DB, ctx: CTX):
    conversation, options = execution_policy.update_mode(db, ctx, conversation_id, body)
    audit(db, ctx, request, 'conversation.permission_mode', 'conversation', conversation.id,
          {'permission_mode': conversation.permission_mode, 'permission_revision': conversation.permission_revision})
    return {'permission_mode': conversation.permission_mode, 'permission_revision': conversation.permission_revision, **options}


# 用已认证的组织、成员与请求标识构造知识访问范围。
def knowledge_scope(ctx, request_id=''):
    return ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, request_id, frozenset(ctx.permissions))


# 生成输入区使用的模型选项，仅暴露名称、协议及可用状态。
def model_option(item):
    return {"id": item.id, "name": item.name, "model_name": item.model_name,
            "provider": item.provider, "is_default": item.is_default,
            "is_available": item.is_enabled and item.model_type == "chat"}


# 验证同组织且启用的对话模型；共享行锁防止配置在提交期间被改写。
def usable_model(db, ctx, model_id):
    if model_id is None:
        return None
    if str(model_id) == get_settings().sandbox_code_desktop_model:
        from app.modules.agents.code_tasks import desktop_admin
        if 'execution:sandbox_code' not in ctx.permissions or not desktop_admin(db, ctx.org_id, ctx.member.id):
            fail(403, 'CODE_SCOPE', '本机编程模型仅限指定组织的管理员')
    item = db.scalar(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id,
        ModelConfig.id == model_id).with_for_update(read=True))
    if not item:
        fail(404, "NOT_FOUND", "模型配置不存在")
    if not item.is_enabled or item.model_type != "chat":
        fail(409, "MODEL_UNAVAILABLE", "该模型当前不可用于对话，请重新选择")
    return item


# 组合消息、附件和评价信息；运行详情通过过滤器移除内部快照字段。
def message_dict(item, attachments, db=None, ctx=None):
    details = public_details(item.run_details)
    content = item.content
    if db is not None and ctx is not None:
        from app.services.knowledge_access import dependencies_allowed, message_dependencies
        from app.services.integration_access import message_allowed
        if details.get('integration') and not message_allowed(db, ctx, item):
            content, attachments, details = '外部来源授权已失效，此回答暂不可用。', [], {'file_unavailable': True}
        elif not ask_files.allowed(db, ctx.org_id, ctx.member.id, (item.run_details or {}).get('_ask_files'), ctx.permissions):
            content, attachments, details = '附件已删除、版本改变或读取权限已撤回，此回答暂不可用。', [], {'file_unavailable': True}
        elif not dependencies_allowed(db, message_dependencies(db, item)):
            content, attachments, details = '资料来源权限或版本已失效，此内容暂不可用。', [], {'knowledge_unavailable': True,
                **({'rag': {'state': 'unavailable', 'candidates': [], 'citations': [], 'evidence_count': 0}} if details.get('rag') else {})}
    if details.get('rag') and ctx is not None:
        from app.modules.rag.history import sanitize
        details['rag'] = sanitize(db, knowledge_scope(ctx), details['rag'])
    return {"id": item.id, "role": item.role, "content": content,
            "client_request_id": item.client_request_id,
            "created_at": item.created_at, "attachments": attachments,
            "status": item.status, "reply_to_id": item.reply_to_id, "run": details,
            **message_feedback.snapshot(item)}


# 按当前文件权限决定附件显示内容，失去权限后不再暴露原文件名。
def attachment_dict(file, ctx, db=None):
    allowed = "files:read" in ctx.permissions and (file.owner_id == ctx.member.id or "files:read_all" in ctx.permissions)
    if file.custodian_kb_id or file.knowledge_dependencies:
        allowed = allowed and db is not None and bool(db.scalar(select(func.kg_file(file.id, 'doc.download'))))
    if not allowed:
        return {"id": file.id, "name": "附件不可用", "size_bytes": 0, "status": "unavailable"}
    return {"id": file.id, "name": file.name, "size_bytes": file.size_bytes, "status": file.status}


# 汇总可用模型、技能和真实能力状态，供输入区展示而不提前启动推理。
@router.get("/options")
def composer_options(db: DB, ctx: CTX):
    require(ctx, "chat:use")
    rows = db.scalars(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id,
        ModelConfig.model_type == "chat", ModelConfig.is_enabled.is_(True)).order_by(
            ModelConfig.is_default.desc(), ModelConfig.created_at, ModelConfig.id))
    settings = get_settings()
    if settings.sandbox_code_desktop_model:
        from app.modules.agents.code_tasks import desktop_admin
        if 'execution:sandbox_code' not in ctx.permissions or not desktop_admin(db, ctx.org_id, ctx.member.id):
            rows = [m for m in rows if str(m.id) != settings.sandbox_code_desktop_model]
    academic_handoff = settings.knowledge_academic_handoff_enabled and bool(db.scalar(select(Agent.id).where(
        Agent.org_id == ctx.org_id, Agent.key.in_(ACADEMIC_AGENT_KEYS), Agent.is_enabled,
        Agent.deleted_at.is_(None)).limit(1)))
    return {"models": [model_option(item) for item in rows], 'ask_file_qa': settings.ask_file_qa_enabled and 'files:read' in ctx.permissions, 'knowledge_academic_handoff': academic_handoff, 'knowledge_plan_handoff': settings.knowledge_plan_handoff_enabled, 'skills': chat_skills.choices(db, ctx),
            "knowledge": {"available": 'rag:read' in ctx.permissions, 'items': [knowledge.base_dict(db, knowledge_scope(ctx), kb)
                for kb in db.scalars(select(KnowledgeBase).where(knowledge.readable(knowledge_scope(ctx))).order_by(KnowledgeBase.name))]
                if 'rag:read' in ctx.permissions else []}, "max_attachments": 10,
            "generation_available": True, "chat_timeout_seconds": get_settings().chat_request_timeout_seconds}


# 使用当前组织的可用模型润色草稿；推理前结束事务，不保存草稿或创建消息。
@router.post('/enhance-prompt')
def enhance_prompt(body: PromptEnhanceIn, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    model = usable_model(db, ctx, body.model_config_id)
    try:
        key = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else ''
    except ValueError:
        fail(503, 'MODEL_SECRET_UNAVAILABLE', '模型密钥暂不可用，请联系管理员重新保存配置')
    connection = ModelConnection(provider=model.provider, model_type='chat', base_url=model.base_url,
        model_name=model.model_name, temperature=model.temperature, max_tokens=min(model.max_tokens, 4096), api_key=key,
        context_window_tokens=model.context_window_tokens)
    messages = prompt_enhancement.prepare_messages(connection, model.context_window_tokens,
        body.content, body.chat_mode, body.max_length)
    lease = prompt_enhancement.acquire(ctx.org_id, ctx.member.id)
    try:
        audit(db, ctx, request, 'prompt.enhance', 'model_config', model.id,
              {'input_length': len(body.content), 'chat_mode': body.chat_mode})
        db.commit()
        return StreamingResponse(prompt_enhancement.events(connection, messages, body.max_length, lease),
            media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
            background=BackgroundTask(prompt_enhancement.release, lease))
    except Exception:
        prompt_enhancement.release(lease)
        raise


# 历史只包含已提交用户消息的个人会话；空草稿与仅系统提示的会话不进入分页和总数。
@router.get("")
def list_conversations(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=100),
                       q: str = Query('', max_length=200), archived: bool = Query(False),
                       project_workspace_id: UUID | None = None, ungrouped: bool = False,
                       standalone: Annotated[bool, Query(description='仅返回未归入当前可用空间的会话')] = False,
                       offset: Annotated[int | None, Query(ge=0, le=2**63-1, description='首条记录的偏移量，指定时优先于 page')] = None):
    require(ctx, "chat:use")
    has_user_message = select(Message.id).where(Message.org_id == Conversation.org_id,
        Message.conversation_id == Conversation.id, Message.role == 'user').exists()
    query = select(Conversation).where(Conversation.org_id == ctx.org_id,
        Conversation.owner_id == ctx.member.id)
    if sum((project_workspace_id is not None, ungrouped, standalone)) > 1:
        fail(422, 'WORKSPACE_FILTER', '一次只能选择一种工作空间筛选条件')
    if project_workspace_id:
        space = db.get(ProjectWorkspace, project_workspace_id)
        if not space or space.owner_id != ctx.member.id or space.org_id != ctx.org_id:
            fail(404, 'WORKSPACE_NOT_FOUND', '工作空间不存在')
        query = query.where(Conversation.project_workspace_id == project_workspace_id)
    elif ungrouped:
        query = query.where(Conversation.project_workspace_id.is_(None))
    elif standalone:
        # 已归档的空间不在侧栏文件夹中，其历史会话仍可从「任务」进入。
        in_active_space = project_workspaces.scoped(ctx.org_id, ctx.member.id).where(
            ProjectWorkspace.id == Conversation.project_workspace_id, ProjectWorkspace.archived_at.is_(None)).exists()
        query = query.where(~in_active_space)
    if archived:
        query = query.where(Conversation.archived_at.is_not(None))
    else:
        query = query.where(Conversation.archived_at.is_(None), has_user_message)
    if q.strip():
        query = query.where(Conversation.title.icontains(q.strip(), autoescape=True))
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    start = offset if offset is not None else (page - 1) * page_size
    items = db.scalars(query.order_by(Conversation.updated_at.desc(), Conversation.id.desc()).offset(start).limit(page_size)).all()
    ids = {item.project_workspace_id for item in items if item.project_workspace_id}
    spaces = {space.id: space for space in db.scalars(select(ProjectWorkspace).where(
        ProjectWorkspace.org_id == ctx.org_id, ProjectWorkspace.owner_id == ctx.member.id, ProjectWorkspace.id.in_(ids)))} if ids else {}
    return {"items": [conversation_dict(item, spaces.get(item.project_workspace_id)) for item in items],
            "total": count, "page": page, "page_size": page_size}


# 批量读取侧栏运行状态；静态路径先于/{conversation_id}注册，避免被UUID路径捕获。
@router.get('/activity')
def conversation_activities(db: DB, ctx: CTX, ids: list[UUID] = Query(default=[], max_length=200)):
    require(ctx, 'chat:use')
    return {'items': conversation_activity.summaries(db, ctx, list(dict.fromkeys(ids)))}


# 校验模型及专家或技能绑定后创建个人会话；省略模式时使用 Ask。
@router.post("", status_code=201)
def create_conversation(body: ConversationCreate, request: Request, db: DB, ctx: CTX):
    require(ctx, "chat:use")
    if body.permission_mode == 'full_access':
        ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    digest = None
    if body.client_request_id:
        payload = body.model_dump(mode='json', exclude_unset=True, exclude={'client_request_id'})
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        key = f'conversation:{ctx.member.id}:{body.client_request_id}'
        db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'), {'key': key})
        previous = db.scalar(select(Conversation).where(Conversation.org_id == ctx.org_id,
            Conversation.owner_id == ctx.member.id, Conversation.create_request_id == body.client_request_id))
        if previous:
            if previous.create_request_digest != digest or previous.archived_at:
                fail(409, 'CONVERSATION_REQUEST_CONFLICT', '创建请求已用于其他参数或已归档的会话')
            return conversation_with_workspace(db, previous)
    if body.permission_mode == 'full_access':
        execution_policy.check_mode_choice(db, ctx, body.permission_mode, body.acknowledged)
    space = project_workspaces.lock_space(db, ctx.org_id, ctx.member.id, body.project_workspace_id, active=True) if body.project_workspace_id else None
    release = None
    if body.agent_key:
        require(ctx, 'agents:use')
        from app.services import definition_catalog as definitions
        from app.services import expert_releases
        definition = definitions.by_key(db, ctx.org_id, body.agent_key)
        release, _ = expert_releases.launch(db, ctx, definition, body.expected_expert_release_id, lock=True)
    model_id = body.model_config_id
    if "model_config_id" not in body.model_fields_set:
        model_id = db.scalar(select(ModelConfig.id).where(ModelConfig.org_id == ctx.org_id,
            ModelConfig.model_type == "chat", ModelConfig.is_enabled.is_(True), ModelConfig.is_default.is_(True)))
    usable_model(db, ctx, model_id)
    skill = chat_skills.resolve(db, ctx, body.skill_id, visible=True, release_id=body.skill_release_id,
                               version=body.skill_version, mode=body.chat_mode) if body.skill_id else None
    if body.knowledge_base_ids:
        knowledge.selected(db, knowledge_scope(ctx), body.knowledge_base_ids)
    item = Conversation(org_id=ctx.org_id, owner_id=ctx.member.id, title=body.title, model_config_id=model_id,
                        agent_key=body.agent_key, skill_id=body.skill_id, chat_mode=body.chat_mode,
                        skill_release_id=UUID(skill['release_id']) if skill and skill.get('release_id') else None,
                        expert_release_id=release.id if release else None,
                        permission_mode=body.permission_mode, permission_revision=int(body.permission_mode == 'full_access'),
                        knowledge_base_ids=[str(ident) for ident in body.knowledge_base_ids],
                        project_workspace_id=body.project_workspace_id, create_request_id=body.client_request_id,
                        create_request_digest=digest)
    if space:
        space.last_used_at = datetime.now(UTC)
    db.add(item)
    db.flush()
    audit(db, ctx, request, "conversation.create", "conversation", item.id,
          {'expert_release_id': str(release.id)} if release else None)
    if body.permission_mode == 'full_access':
        audit(db, ctx, request, 'conversation.permission_mode', 'conversation', item.id,
              {'permission_mode': item.permission_mode, 'permission_revision': item.permission_revision})
    return conversation_with_workspace(db, item)


# 返回本人会话及当前模型、技能选择，失效选择会带出不可用状态。
@router.get("/{conversation_id}")
def get_conversation(conversation_id: UUID, db: DB, ctx: CTX):
    require(ctx, "chat:use")
    item = own_conversation(db, ctx, conversation_id)
    has_messages = db.scalar(select(select(Message.id).where(
        Message.org_id == ctx.org_id, Message.conversation_id == item.id).exists()))
    selected = db.get(ModelConfig, item.model_config_id) if item.model_config_id else None
    origin = None
    if item.agent_key:
        first = db.scalar(select(Message.run_details).where(Message.org_id == ctx.org_id, Message.conversation_id == item.id,
            Message.role == 'user').order_by(Message.created_at, Message.id).limit(1))
        if first and first.get('workspace_request'):
            origin = first.get('source_conversation_id')
    return {**conversation_with_workspace(db, item), "selected_model": model_option(selected) if selected else None,
            'selected_skill': chat_skills.selection(db, ctx, item.skill_id, item.skill_release_id), 'has_messages': has_messages,
            **({'source_conversation_id': origin} if origin else {})}


@router.get('/{conversation_id}/reference-files')
def reference_files(conversation_id: UUID, db: DB, ctx: CTX, q: str = Query('', max_length=200),
                    page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=100)):
    require(ctx, 'chat:use')
    require(ctx, 'files:read')
    item = own_conversation(db, ctx, conversation_id)
    return conversation_workspaces.reference_files(db, ctx, item, q, page, page_size)


@router.get('/{conversation_id}/workspace-artifacts')
def workspace_artifacts(conversation_id: UUID, db: DB, ctx: CTX):
    from app.api.files import file_dict
    require(ctx, 'chat:use')
    item = own_conversation(db, ctx, conversation_id)
    return {'items': [{**file_dict(file), 'source_message_id': message_id}
                      for file, message_id in conversation_workspaces.artifacts(db, ctx, item).values()]}


@router.patch('/{conversation_id}/workspace')
def change_workspace(conversation_id: UUID, body: WorkspaceBindingIn, request: Request, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    item = own_conversation(db, ctx, conversation_id)
    space = conversation_workspaces.move(db, ctx, item, body)
    audit(db, ctx, request, 'conversation.workspace', 'conversation', item.id,
          {'project_workspace_id': str(space.id) if space else None, 'artifact_count': len(set(body.artifact_ids))})
    return conversation_dict(item, space)


@router.patch('/{conversation_id}/mode')
def select_mode(conversation_id: UUID, body: ConversationModeIn, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    no_active_task(db, ctx, conversation_id)
    item = own_conversation(db, ctx, conversation_id)
    db.refresh(item, with_for_update=True)
    no_active_task(db, ctx, item.id)
    if item.archived_at:
        fail(404, 'NOT_FOUND', '会话已归档')
    if item.agent_key:
        fail(409, 'AGENT_CONVERSATION', '专家会话使用其自己的执行流程，请在普通对话切换模式')
    if body.chat_mode == 'plan' and item.knowledge_base_ids:
        fail(409, 'KNOWLEDGE_ASK_ONLY', '请先取消知识库选择，再切换规划模式')
    if body.chat_mode == 'ask' and item.skill_id:
        from app.modules.skills.guided import is_guided
        if is_guided(chat_skills.selection(db, ctx, item.skill_id, item.skill_release_id)):
            fail(409, 'SKILL_MODE_REQUIRED', '请先移除会话默认的工具型技能，再切换为普通问答')
    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().chat_request_timeout_seconds + 30)
    if db.scalar(select(Message.id).where(Message.org_id == ctx.org_id, Message.conversation_id == item.id,
            Message.status == 'streaming', Message.created_at > cutoff).limit(1)):
        fail(409, 'CHAT_RUNNING', '请停止当前回答或等待完成后再切换模式')
    item.chat_mode = body.chat_mode
    item.updated_at = datetime.now(UTC)
    audit(db, ctx, request, 'conversation.mode', 'conversation', item.id, {'chat_mode': body.chat_mode})
    db.flush()
    return conversation_with_workspace(db, item)


# 变更会话知识库前检查归属和活动运行，校验所选知识库后保存选择并审计。
@router.patch('/{conversation_id}/knowledge')
def select_knowledge(conversation_id: UUID, body: ConversationKnowledgeIn, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    no_active_task(db, ctx, conversation_id)
    item = own_conversation(db, ctx, conversation_id)
    db.refresh(item, with_for_update=True)
    no_active_task(db, ctx, item.id)
    if item.archived_at:
        fail(404, 'NOT_FOUND', '会话已归档')
    if body.knowledge_base_ids and (item.agent_key or item.chat_mode != 'ask'):
        fail(409, 'KNOWLEDGE_ASK_ONLY', '知识库问答请使用普通 Ask 模式')
    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().chat_request_timeout_seconds + 30)
    if db.scalar(select(Message.id).where(Message.org_id == ctx.org_id, Message.conversation_id == item.id,
            Message.status == 'streaming', Message.created_at > cutoff).limit(1)):
        fail(409, 'CHAT_RUNNING', '请先停止当前回答或等待完成')
    if body.knowledge_base_ids:
        knowledge.selected(db, knowledge_scope(ctx), body.knowledge_base_ids)
    item.knowledge_base_ids = [str(ident) for ident in body.knowledge_base_ids]
    item.updated_at = datetime.now(UTC)
    audit(db, ctx, request, 'conversation.knowledge', 'conversation', item.id, {'knowledge_base_ids': item.knowledge_base_ids})
    return conversation_with_workspace(db, item)


# 校验技能权限、支持范围及版本，再锁定会话保存选择；生成中拒绝更换。
@router.patch('/{conversation_id}/skill')
def select_skill(conversation_id: UUID, body: ConversationSkillIn, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    no_active_task(db, ctx, conversation_id)
    item = own_conversation(db, ctx, conversation_id)
    if item.agent_key:
        fail(409, 'AGENT_CONVERSATION', 'Agent 会话使用其自己的技能流程，请在普通对话选择 Skill')
    db.refresh(item, with_for_update=True)
    no_active_task(db, ctx, item.id)
    if item.archived_at:
        fail(404, 'NOT_FOUND', '会话已归档')
    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().chat_request_timeout_seconds + 30)
    if db.scalar(select(Message.id).where(Message.org_id == ctx.org_id, Message.conversation_id == item.id,
            Message.status == 'streaming', Message.created_at > cutoff).limit(1)):
        fail(409, 'CHAT_RUNNING', '请停止当前回答或等待完成后再切换 Skill')
    same_binding = body.skill_id == item.skill_id and body.skill_release_id == item.skill_release_id
    skill = chat_skills.resolve(db, ctx, body.skill_id, visible=not same_binding,
        release_id=body.skill_release_id, pinned=same_binding, version=body.skill_version, mode=item.chat_mode) if body.skill_id else None
    item.skill_id = body.skill_id
    item.skill_release_id = UUID(skill['release_id']) if skill and skill.get('release_id') else None
    item.updated_at = datetime.now(UTC)
    audit(db, ctx, request, 'conversation.skill', 'conversation', item.id,
          {'skill_id': skill['id'] if skill else None, 'skill_version': skill['version'] if skill else None,
           'skill_release_id': skill.get('release_id') if skill else None})
    db.flush()
    return {**conversation_with_workspace(db, item),
            'selected_skill': chat_skills.selection(db, ctx, item.skill_id, item.skill_release_id)}


# 先锁模型再锁会话保存选择，保持与配置删除一致的锁顺序。
@router.patch("/{conversation_id}/model")
def select_model(conversation_id: UUID, body: ConversationModelIn, request: Request, db: DB, ctx: CTX):
    require(ctx, "chat:use")
    no_active_task(db, ctx, conversation_id)
    item = own_conversation(db, ctx, conversation_id)
    # 与配置删除保持模型在前、会话在后的锁顺序。
    usable_model(db, ctx, body.model_config_id)
    db.refresh(item, with_for_update=True)
    no_active_task(db, ctx, item.id)
    if item.archived_at:
        fail(404, "NOT_FOUND", "会话已归档")
    item.model_config_id = body.model_config_id
    item.updated_at = datetime.now(UTC)
    audit(db, ctx, request, "conversation.model", "conversation", item.id,
          {"model_config_id": str(body.model_config_id) if body.model_config_id else None})
    db.flush()
    return conversation_with_workspace(db, item)


# 仅修改本人未归档会话标题并记录审计，不改写消息内容。
@router.patch("/{conversation_id}")
def rename_conversation(conversation_id: UUID, body: ConversationIn, request: Request, db: DB, ctx: CTX):
    require(ctx, "chat:use")
    item = own_conversation(db, ctx, conversation_id)
    item.title = body.title
    audit(db, ctx, request, "conversation.rename", "conversation", item.id)
    db.flush()
    return conversation_with_workspace(db, item)


# 对本人会话执行软归档，保留消息、附件与运行事实。
@router.delete("/{conversation_id}")
def archive_conversation(conversation_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, "chat:use")
    item = own_conversation(db, ctx, conversation_id)
    db.refresh(item, with_for_update=True)
    if item.archived_at:
        return {"ok": True}
    execution_policy.assert_idle(db, ctx, item, operation='归档会话')
    item.archived_at = datetime.now(UTC)
    audit(db, ctx, request, "conversation.archive", "conversation", item.id)
    return {"ok": True}


@router.post('/{conversation_id}/restore')
def restore_conversation(conversation_id: UUID, request: Request, db: DB, ctx: CTX):
    """恢复本组织本人归档会话，不变更模型、资料授权及原有消息。"""
    require(ctx, 'chat:use')
    item = db.scalar(select(Conversation).where(Conversation.id == conversation_id,
        Conversation.org_id == ctx.org_id, Conversation.owner_id == ctx.member.id).with_for_update())
    if not item:
        fail(404, 'NOT_FOUND', '会话不存在')
    if item.archived_at is not None:
        item.archived_at = None
        item.updated_at = datetime.now(UTC)
        audit(db, ctx, request, 'conversation.restore', 'conversation', item.id)
        db.flush()
    return conversation_with_workspace(db, item)


# 分页读取本人会话消息，并批量补齐有权查看的附件，避免逐条查询。
@router.get("/{conversation_id}/messages")
def messages(conversation_id: UUID, db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100)):
    require(ctx, "chat:use")
    own_conversation(db, ctx, conversation_id)
    query = select(Message).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation_id)
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    items = list(db.scalars(query.order_by(Message.created_at.desc(), Message.id.desc()).offset((page - 1) * page_size).limit(page_size)))
    items.reverse()
    grouped = {item.id: [] for item in items}
    if items:
        rows = db.execute(select(MessageAttachment.message_id, FileAsset).join(FileAsset,
            (FileAsset.org_id == MessageAttachment.org_id) & (FileAsset.id == MessageAttachment.file_id)).where(
                MessageAttachment.org_id == ctx.org_id, MessageAttachment.message_id.in_(grouped)).order_by(MessageAttachment.position))
        for message_id, file in rows:
            grouped[message_id].append(attachment_dict(file, ctx, db))
    return {"items": [message_dict(item, grouped[item.id], db, ctx) for item in items],
            "total": count, "page": page, "page_size": page_size}


@router.get('/{conversation_id}/messages/{message_id}/file-citations/{number}')
def file_citation(conversation_id: UUID, message_id: UUID, number: int, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    own_conversation(db, ctx, conversation_id)
    msg = db.get(Message, message_id)
    if msg and msg.org_id == ctx.org_id and msg.conversation_id == conversation_id and msg.status == 'complete':
        sources = message_dict(msg, [], db, ctx)['run'].get('file_sources', {})
        for item in sources.get('citations', []):
            if item['n'] == number:
                return item
    fail(404, 'ASK_FILE_UNAVAILABLE', '附件引文不存在或已不可用')


@router.get('/{conversation_id}/messages/{message_id}/file-citations/{number}/download')
def download_cited_file(conversation_id: UUID, message_id: UUID, number: int, request: Request, db: DB, ctx: CTX):
    from urllib.parse import quote
    from app.api.files import own_file
    from app.modules.agents.task_files import read_verified_object
    from app.integrations.models import ModelCallError
    from minio.error import MinioException
    from urllib3.exceptions import HTTPError

    ctx = fresh_actor(db, ctx, 'files:read', shared=True)
    source = file_citation(conversation_id, message_id, number, db, ctx)
    file = own_file(db, ctx, UUID(source['file_id']))
    try:
        raw, _ = read_verified_object(file.bucket, file.object_key, file.size_bytes, file.sha256, source['sha256'])
    except (ModelCallError, MinioException, OSError, HTTPError):
        fail(409, 'ASK_FILE_UNAVAILABLE', '引文对应的原文件版本已不可读取')
    # Recheck all sources after storage I/O, including deletion of another file in this answer.
    file_citation(conversation_id, message_id, number, db, ctx)
    audit(db, ctx, request, 'file.download', 'file', file.id)
    return Response(raw, media_type='application/octet-stream', headers={'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff', 'Content-Disposition': "attachment; filename*=UTF-8''" + quote(file.name, safe='')})


# 锁定本人助手消息保存赞踩；相同评价幂等，取消时保留最近操作元数据。
@router.patch('/{conversation_id}/messages/{message_id}/feedback')
def set_message_feedback(conversation_id: UUID, message_id: UUID, body: MessageFeedbackIn, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    conversation = own_conversation(db, ctx, conversation_id)
    item = db.scalar(select(Message).where(Message.org_id == ctx.org_id,
        Message.conversation_id == conversation.id, Message.id == message_id).with_for_update())
    if not item:
        fail(404, 'NOT_FOUND', '回答不存在')
    if item.role != 'assistant' or not item.content.strip():
        fail(422, 'MESSAGE_FEEDBACK_UNAVAILABLE', '只能评价有内容的助手回答')
    if item.status == 'streaming':
        fail(409, 'MESSAGE_STILL_STREAMING', '请等待回答结束后再评价')
    # 按 finish_run 的顺序先锁消息，再锁会话，避免交叉等待。
    # 若仍在生成，应在等待会话行锁之前拒绝请求。
    db.refresh(conversation, with_for_update=True)
    if conversation.archived_at:
        fail(404, 'NOT_FOUND', '会话已归档')
    if item.feedback != body.feedback:
        previous = item.feedback
        item.feedback, item.feedback_by_id, item.feedback_updated_at = body.feedback, ctx.member.id, datetime.now(UTC)
        audit(db, ctx, request, 'message.feedback', 'message', item.id, {'previous': previous, 'feedback': body.feedback})
        db.flush()
    return {'message_id': item.id, **message_feedback.snapshot(item)}


# 汇总本人会话的有效评价，不扩大到其他成员的私有回答。
@router.get('/{conversation_id}/feedback-summary')
def feedback_summary(conversation_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    own_conversation(db, ctx, conversation_id)
    likes, dislikes = db.execute(select(func.count().filter(Message.feedback == 'like'),
        func.count().filter(Message.feedback == 'dislike')).where(Message.org_id == ctx.org_id,
            Message.conversation_id == conversation_id, Message.feedback.is_not(None))).one()
    return {'likes': likes, 'dislikes': dislikes, 'rated_answers': likes + dislikes}


# 把文字和经逐个授权的附件关联保存为用户消息；该路径不读取附件内容或调用模型。
@router.post("/{conversation_id}/messages", status_code=201)
def save_message(conversation_id: UUID, body: MessageIn, request: Request, db: DB, ctx: CTX):
    require(ctx, "chat:use")
    conversation = own_conversation(db, ctx, conversation_id)
    previous = None
    digest = hashlib.sha256(body.model_dump_json(exclude_none=True).encode()).hexdigest()
    if body.client_request_id:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {'key': f'note:{conversation.id}:{body.client_request_id}'})
        previous = db.scalar(select(Message).where(Message.org_id == ctx.org_id,
            Message.conversation_id == conversation_id, Message.client_request_id == body.client_request_id))
    if previous is None:
        snapshot = project_workspaces.snapshot_for_conversation(db, conversation, body.expected_workspace_revision)
    attachments = []
    if body.attachment_ids:
        require(ctx, "files:read")
        query = select(FileAsset).where(FileAsset.org_id == ctx.org_id,
            FileAsset.id.in_(body.attachment_ids), FileAsset.status == "ready", func.kg_file(FileAsset.id, 'doc.download'))
        if "files:read_all" not in ctx.permissions:
            query = query.where(FileAsset.owner_id == ctx.member.id)
        available = {file.id: file for file in db.scalars(query.order_by(FileAsset.id).with_for_update(read=True))}
        if len(available) != len(body.attachment_ids):
            fail(404, "ATTACHMENT_UNAVAILABLE", "部分附件不存在或已不可用，请重新选择")
        attachments = [available[file_id] for file_id in body.attachment_ids]
    if previous is not None:
        previous_files = list(db.scalars(select(MessageAttachment.file_id)
            .where(MessageAttachment.message_id == previous.id, MessageAttachment.org_id == ctx.org_id)
            .order_by(MessageAttachment.position)))
        details = previous.run_details or {}
        if (previous.role != 'user' or (details and details.get('_note_request_digest') != digest)
                or previous.content != body.content or previous_files != body.attachment_ids):
            fail(409, 'MESSAGE_REQUEST_CONFLICT', '同一保存请求不能用于不同的消息')
        return message_dict(previous, [attachment_dict(file, ctx, db) for file in attachments], db, ctx)
    item = Message(org_id=ctx.org_id, conversation_id=conversation_id, role="user", content=body.content,
                   client_request_id=body.client_request_id, created_at=datetime.now(UTC))
    if snapshot['project_workspace_id'] or body.expected_workspace_revision is not None:
        item.run_details = {'_workspace_snapshot': snapshot, '_note_request_digest': digest}
    db.add(item)
    conversation.updated_at = datetime.now(UTC)
    if conversation.title == "新会话":
        conversation.title = (body.content or attachments[0].name)[:32]
    db.flush()
    db.add_all([MessageAttachment(org_id=ctx.org_id, message_id=item.id, file_id=file.id, position=index)
                for index, file in enumerate(attachments)])
    audit(db, ctx, request, "message.save", "message", item.id, {"attachment_count": len(attachments)})
    return message_dict(item, [attachment_dict(file, ctx, db) for file in attachments], db, ctx)


# 冻结模型、模式及技能，短事务保存问题和助手占位，再启动后台执行及 SSE 订阅。
# 请求中的选择用于检测旧页面状态；锁后再次校验，网络生成期间不长期占用数据库事务。
@router.post("/{conversation_id}/runs")
def run(conversation_id: UUID, body: ChatRunIn, request: Request, db: DB, ctx: CTX):
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    require(ctx, "chat:use")
    conversation = own_conversation(db, ctx, conversation_id)
    turn_digest = None
    if body.selection or body.expected_workspace_revision is not None or body.skill_release_id or body.retry_from_assistant_message_id:
        key = f'ask:{ctx.member.id}:{conversation_id}:{body.client_request_id}'
        db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'), {'key': key})
        turn_digest = hashlib.sha256(body.model_dump_json(exclude_none=True).encode()).hexdigest()
        previous_run = db.scalar(select(Message).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation_id,
            Message.role == 'assistant', Message.client_request_id == body.client_request_id))
        if previous_run:
            if (previous_run.run_details or {}).get('_turn_request_digest') != turn_digest:
                fail(409, 'CHAT_REQUEST_CONFLICT', '相同请求编号不能提交不同内容或能力')
            if not ask_files.allowed(db, ctx.org_id, ctx.member.id,
                    previous_run.run_details.get('_ask_files'), ctx.permissions):
                fail(404, 'ASK_FILE_UNAVAILABLE', '原问题的附件已不可用')
            from app.services.knowledge_access import guard_dependencies, message_dependencies
            guard_dependencies(db, message_dependencies(db, previous_run))
            receipt = {'type': 'accepted', 'run_id': str(previous_run.id)}
            return Response('data: ' + json.dumps(receipt) + '\n\n', media_type='text/event-stream',
                headers={'Cache-Control': 'no-store'})
    if conversation.agent_key:
        fail(409, 'AGENT_CONVERSATION', '请通过所选智能体运行本次对话')
    if body.attachment_ids and not get_settings().ask_file_qa_enabled:
        fail(409, 'ASK_FILE_DISABLED', '附件问答入口暂未开放，可以仅保存到会话')
    if body.attachment_ids and conversation.chat_mode != 'ask':
        fail(422, 'ASK_FILE_MODE', '请在普通 Ask 中基于附件提问')
    if not conversation.model_config_id:
        fail(409, "MODEL_REQUIRED", "请先选择对话模型")
    model = usable_model(db, ctx, conversation.model_config_id)
    selected_mode = conversation.chat_mode
    knowledge_ids = list(conversation.knowledge_base_ids)
    if knowledge_ids:
        if selected_mode != 'ask':
            fail(409, 'KNOWLEDGE_ASK_ONLY', '知识库问答请使用普通 Ask 模式')
        knowledge.selected(db, knowledge_scope(ctx), knowledge_ids)
    if 'chat_mode' in body.model_fields_set and body.chat_mode != selected_mode:
        fail(409, 'CHAT_MODE_CHANGED', '会话模式已变化，请刷新后重新发送')
    mode_snapshot = chat_modes.freeze(selected_mode)
    selected_skill_id = conversation.skill_id
    selected_release_id = conversation.skill_release_id
    selection = body.selection
    if body.user_message_id and not body.retry_from_assistant_message_id:
        previous = db.scalar(select(Message).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation.id,
            Message.id == body.user_message_id, Message.role == 'user'))
        if previous and (old := (previous.run_details or {}).get('_turn_skill')):
            from app.modules.agents.turn_capabilities import TurnSelection
            selection = TurnSelection.model_validate(old)
    if 'skill_id' in body.model_fields_set and body.skill_id != selected_skill_id:
        fail(409, 'SKILL_CHANGED', '会话所选 Skill 已变化，请刷新后重新发送')
    if body.retry_from_assistant_message_id:
        origin = db.scalar(select(Message).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation.id,
            Message.id == body.retry_from_assistant_message_id, Message.role == 'assistant',
            Message.reply_to_id == body.user_message_id, Message.status != 'streaming'))
        if not origin or (origin.run_details or {}).get('task_run_id'):
            fail(404, 'NOT_FOUND', '原问答运行不存在')
        skill_snapshot = (origin.run_details or {}).get('_skill_snapshot')
        if skill_snapshot:
            chat_skills.require_snapshot(db, ctx.org_id, skill_snapshot, ctx.permissions)
    elif selection:
        if selection.kind not in {'review', 'skill'} or not selection.definition_id or selection.source_message_id:
            fail(422, 'CAPABILITY_INPUT', '此入口仅支持文本技能')
        from app.modules.agents.turn_capabilities import resolve_method
        skill_snapshot = resolve_method(db, ctx, selection)
    else:
        skill_snapshot = chat_skills.resolve(db, ctx, selected_skill_id, release_id=selected_release_id,
            pinned=True, version=body.skill_version) if selected_skill_id else None
        if body.skill_release_id and (not skill_snapshot or skill_snapshot.get('release_id') != str(body.skill_release_id)):
            fail(409, 'SKILL_VERSION_CHANGED', '会话技能发布版本已变化，请重新确认后提交')
    preamble = chat_skills.preamble(skill_snapshot) + chat_modes.preamble(mode_snapshot)
    try:
        key = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else ''
    except ValueError:
        fail(503, 'MODEL_SECRET_UNAVAILABLE', '模型密钥无法读取，请联系管理员重新配置')
    connection = ModelConnection(provider=model.provider, model_type='chat', base_url=model.base_url,
        model_name=model.model_name, temperature=model.temperature, max_tokens=model.max_tokens, api_key=key,
        context_window_tokens=model.context_window_tokens)
    no_active_task(db, ctx, conversation_id)
    run_id = uuid4()
    lease = acquire_run(ctx.org_id, conversation_id, run_id)
    try:
        workspace_snapshot = conversation_workspaces.ask_snapshot(db, conversation, body)
        no_active_task(db, ctx, conversation_id)
        if conversation.archived_at:
            fail(404, 'NOT_FOUND', '会话已归档')
        if conversation.model_config_id != model.id:
            fail(409, 'MODEL_CHANGED', '会话模型已发生变化，请重新发送')
        if conversation.skill_id != selected_skill_id or conversation.skill_release_id != selected_release_id:
            fail(409, 'SKILL_CHANGED', '会话所选 Skill 已变化，请重新发送')
        if conversation.chat_mode != selected_mode:
            fail(409, 'CHAT_MODE_CHANGED', '会话模式已变化，请刷新后重新发送')
        if conversation.knowledge_base_ids != knowledge_ids:
            fail(409, 'KNOWLEDGE_CHANGED', '会话知识库已变化，请刷新后重新发送')
        if db.scalar(select(Message.id).where(Message.org_id == ctx.org_id,
                Message.conversation_id == conversation_id, Message.client_request_id == body.client_request_id)):
            fail(409, 'MESSAGE_ALREADY_SUBMITTED', '此请求已提交，请刷新会话查看结果')
        pending = list(db.scalars(select(Message).where(Message.org_id == ctx.org_id,
            Message.conversation_id == conversation_id, Message.status == 'streaming')))
        cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().chat_request_timeout_seconds + 30)
        if any(item.created_at > cutoff for item in pending):
            fail(409, 'CHAT_RUNNING', '本会话已有回答正在生成，请先停止或等待完成')
        for item in pending:
            item.status = 'failed'
            item.run_details = {**item.run_details, 'error_code': 'RUN_INTERRUPTED', 'error_message': '上次生成意外中断，可重新生成'}
        bound = []
        if body.user_message_id:
            user = db.scalar(select(Message).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation_id,
                Message.id == body.user_message_id, Message.role == 'user'))
            latest = db.scalar(select(Message.id).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation_id,
                Message.role == 'user').order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
            if user is None:
                fail(404, 'NOT_FOUND', '问题不存在')
            if latest != user.id:
                fail(409, 'RETRY_NOT_LATEST', '只能重新生成最近一条问题的回答')
            ids = list(db.scalars(select(MessageAttachment.file_id).where(MessageAttachment.org_id == ctx.org_id,
                MessageAttachment.message_id == user.id).order_by(MessageAttachment.position)))
            bound = (user.run_details or {}).get('_ask_file_inputs', [])
            if not user.content or (ids and not bound):
                fail(422, 'ATTACHMENT_READING_UNAVAILABLE', '请将已保存的附件和问题重新提交为附件问答')
            if bound and (selected_mode != 'ask' or [str(ident) for ident in ids] != [r['id'] for r in bound]
                    or not ask_files.allowed(db, ctx.org_id, ctx.member.id, bound, ctx.permissions)):
                fail(404, 'ASK_FILE_UNAVAILABLE', '原问题的附件已不可用或版本已改变')
        else:
            validate_question(model.provider, model.context_window_tokens, model.max_tokens, body.content, preamble=preamble)
            user = Message(org_id=ctx.org_id, conversation_id=conversation_id, role='user', content=body.content,
                           created_at=datetime.now(UTC))
            if body.attachment_ids:
                if len(set(body.attachment_ids)) != len(body.attachment_ids):
                    fail(422, 'DUPLICATE_ATTACHMENT', '同一文件请只选择一次')
                bound = ask_files.bind(db, ctx, body.attachment_ids, body.attachment_entry_ids,
                                       workspace_id=conversation.project_workspace_id)
                user.run_details = {'_ask_file_inputs': bound}
            if selection:
                user.run_details = {**(user.run_details or {}), '_turn_skill': selection.model_dump(mode='json', exclude_none=True)}
            if skill_snapshot:
                user.run_details = {**(user.run_details or {}), 'skill': chat_skills.public_snapshot(skill_snapshot)}
            db.add(user)
            db.flush()
            db.add_all([MessageAttachment(org_id=ctx.org_id, message_id=user.id, file_id=UUID(r['id']), position=i)
                        for i, r in enumerate(bound)])
        validate_question(model.provider, model.context_window_tokens, model.max_tokens, user.content, preamble=preamble)
        state = conversation_state(db, ctx.org_id, ctx.member.id, conversation_id)
        # 只允许重试最近的问题；如果摘要覆盖了该问题，需要使对应前缀失效。
        if body.user_message_id and state.covered_until_created_at and user.created_at <= state.covered_until_created_at:
            state.summary_text, state.status = '', 'stale'
            state.covered_until_message_id = state.covered_until_created_at = None
            state.epoch += 1
        context_request = {'org_id': ctx.org_id, 'owner_id': ctx.member.id, 'conversation_id': conversation_id,
            'execution_epoch': ctx.member.execution_epoch, 'session_id': ctx.session.id,
            'user_id': user.id, 'provider': model.provider, 'window': model.context_window_tokens,
            'output': model.max_tokens, 'can_memory': 'memory:use' in ctx.permissions, 'preamble': preamble,
            'knowledge_base_ids': knowledge_ids, 'actor_id': ctx.user.id, 'permissions': list(ctx.permissions),
            'request_id': request.state.request_id,
            'skill': chat_skills.public_snapshot(skill_snapshot) if skill_snapshot else None,
            'mode': chat_modes.public_snapshot(mode_snapshot)}
        if not skill_snapshot:
            context_request['answer_suffixes'] = chat_modes.answer_suffixes(mode_snapshot, knowledge=bool(knowledge_ids), files=bool(bound))
        permission_snapshot = execution_policy.resolve_run_policy(db, ctx, conversation, body.expected_permission_revision)
        context_request['permission_snapshot'] = permission_snapshot
        if bound:
            context_request['ask_files'] = bound
        assistant = Message(id=run_id, org_id=ctx.org_id, conversation_id=conversation_id, role='assistant', content='',
            status='streaming', reply_to_id=user.id, client_request_id=body.client_request_id,
            created_at=datetime.now(UTC) + timedelta(microseconds=1),
            run_details={'model_id': str(model.id), 'model_name': model.model_name, 'model_label': model.name,
                         '_access': {'owner_id': str(ctx.member.id), 'session_id': str(ctx.session.id),
                                     'epoch': ctx.member.execution_epoch},
                         'provider': model.provider, 'mode': chat_modes.public_snapshot(mode_snapshot), '_mode_snapshot': mode_snapshot})
        db.add(assistant)
        assistant.run_details = {**assistant.run_details, 'permission_snapshot': permission_snapshot,
                                 '_workspace_snapshot': {**workspace_snapshot, 'materials': [
                                     {'file_id': ref['id'], 'sha256': ref['sha256'], 'entry_id': ref.get('entry_id')}
                                     for ref in bound]}}
        if turn_digest:
            assistant.run_details = {**assistant.run_details, '_turn_request_digest': turn_digest}
        if bound:
            assistant.run_details = {**assistant.run_details, '_ask_files': bound}
        if skill_snapshot:
            skill_market.count(db, ctx.org_id, UUID(skill_snapshot['id']), 'uses')
            assistant.run_details = {**assistant.run_details, 'skill': chat_skills.public_snapshot(skill_snapshot),
                                     '_skill_snapshot': skill_snapshot}
            if selection:
                assistant.run_details = {**assistant.run_details, 'capability': {
                **selection.model_dump(mode='json', exclude_none=True), 'name': skill_snapshot['name']}}
        conversation.updated_at = datetime.now(UTC)
        if conversation.title == '新会话':
            conversation.title = user.content[:32]
        audit(db, ctx, request, 'conversation.run.started', 'message', run_id,
              {'model_id': str(model.id), 'user_message_id': str(user.id), 'mode': chat_modes.public_snapshot(mode_snapshot),
               **({'skill': chat_skills.public_snapshot(skill_snapshot)} if skill_snapshot else {})})
        db.flush()
        user_data = public_message(user)
        user_data['attachments'] = [{'id': r['id'], 'name': r['name'], 'size_bytes': r['size_bytes'], 'status': 'ready'} for r in bound]
        org_id, actor_id, request_id = ctx.org_id, ctx.user.id, request.state.request_id
        db.commit()
        subscription = from_thread.run(start_run, connection, [], user_data, run_id, conversation_id,
            org_id, actor_id, request_id, lease, context_request)
        return StreamingResponse(subscription, media_type='text/event-stream',
            headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})
    except Exception:
        release_run(lease, ctx.org_id, run_id)
        raise


# 请求停止本人回答；没有活动租约时回收遗留 streaming 记录，保留已收到内容。
@router.post('/{conversation_id}/runs/{run_id}/cancel')
def cancel_run(conversation_id: UUID, run_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    own_conversation(db, ctx, conversation_id)
    item = db.scalar(select(Message).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation_id,
        Message.id == run_id, Message.role == 'assistant'))
    if item is None:
        fail(404, 'NOT_FOUND', '回答不存在')
    if item.run_details.get('task_run_id'):
        from app.services import task_runs
        task_runs.cancel(db, ctx, run_id)
        audit(db, ctx, request, 'task.cancel', 'task_run', run_id)
        return {'ok': True, 'status': 'cancelled'}
    if item.status == 'streaming':
        request_cancel(ctx.org_id, run_id)
        if not run_is_active(ctx.org_id, conversation_id, run_id):
            db.refresh(item, with_for_update=True)
            if item.status == 'streaming':
                item.status = 'cancelled'
                item.run_details = {**item.run_details, 'error_code': 'RUN_INTERRUPTED'}
                audit(db, ctx, request, 'conversation.run.cancelled', 'message', item.id, {'error_code': 'RUN_INTERRUPTED'})
    return {'ok': True, 'status': item.status}
