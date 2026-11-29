# 管理个人记忆条目、使用偏好和组织记忆设置，供记忆管理页面调用。
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update

from app.api.deps import CTX, DB, require
from app.api.chat import own_conversation
from app.core.errors import fail
from app.core.validation import DatabaseText
from app.models.entities import Conversation, Message, ModelConfig, Organization
from app.models.memory import MemoryItem, MemoryJob, MemorySource
from app.services.audit import audit
from app.services.personal_memory import (changed, conversation_state, create_item, fingerprint,
    forget_item, item_dict, preferences, queue_index, safe_content, validate_unique, enqueue)

router = APIRouter(tags=['记忆'])


class PreferencesIn(BaseModel):
    read_enabled: bool
    collect_enabled: bool = False


class MemoryIn(BaseModel):
    content: DatabaseText = Field(min_length=1, max_length=2000)
    category: Literal['preference', 'fact', 'constraint', 'decision'] = 'fact'
    memory_key: DatabaseText | None = Field(default=None, min_length=1, max_length=64)
    entity_key: DatabaseText | None = Field(default=None, min_length=1, max_length=128)
    message_id: UUID | None = None
    confirmed: bool = True
    expires_at: datetime | None = None

    # 要求到期时间包含时区，避免本地时间被错误解释为服务器时间。
    @field_validator('expires_at')
    @classmethod
    def aware_expiry(cls, value):
        if value and (value.tzinfo is None or value <= datetime.now(UTC)):
            raise ValueError('有效期需要为带时区的将来时间')
        return value


class MemoryUpdate(MemoryIn):
    expected_version: int = Field(ge=1)


class SettingsIn(BaseModel):
    summary_model_id: UUID | None = None
    embedding_model_id: UUID | None = None
    allow_shared: bool = False


# 校验个人记忆管理权限，防止仅有聊天权限的成员直接修改记忆。
def self_access(ctx):
    require(ctx, 'chat:use'); require(ctx, 'memory:manage_self')


# 输出成员的读取、候选收集开关及版本信息，不包含记忆正文。
def pref_dict(pref):
    return {key: getattr(pref, key) for key in ('read_enabled', 'collect_enabled', 'memory_epoch', 'revision')}


# 按组织和成员查找指定记忆，可选行锁用于串行修改和版本复核。
def own_item(db, ctx, item_id):
    row = db.scalar(select(MemoryItem).where(MemoryItem.id == item_id, MemoryItem.org_id == ctx.org_id,
        MemoryItem.owner_id == ctx.member.id).with_for_update())
    if not row or row.status == 'forgotten':
        fail(404, 'NOT_FOUND', '记忆不存在')
    return row


# 读取个人记忆开关及处理能力状态，并按需建立默认偏好记录。
@router.get('/memory/preferences')
def get_preferences(db: DB, ctx: CTX):
    self_access(ctx)
    pref = preferences(db, ctx.org_id, ctx.member.id)
    org = db.get(Organization, ctx.org_id)
    from app.integrations.cache import cache
    try:
        online = bool(cache.exists('hg:v1:memory-worker:heartbeat'))
    except Exception:
        online = False
    return pref_dict(pref) | {'worker_online': online, 'summary_configured': bool(org.memory_summary_model_id),
        'embedding_configured': bool(org.memory_embedding_model_id)}


# 锁定个人偏好后修改开关并递增修订号，使后续上下文读取新状态。
@router.patch('/memory/preferences')
def update_preferences(body: PreferencesIn, request: Request, db: DB, ctx: CTX):
    self_access(ctx)
    if body.read_enabled or body.collect_enabled:
        require(ctx, 'memory:use')
    pref = preferences(db, ctx.org_id, ctx.member.id, lock=True)
    pref.read_enabled, pref.collect_enabled = body.read_enabled, body.collect_enabled
    changed(db, pref)
    audit(db, ctx, request, 'memory.preferences', 'membership', ctx.member.id, body.model_dump())
    return pref_dict(pref)


# 读取组织记忆处理模型配置和安全选项，模型管理员才可维护这些设置。
@router.get('/memory/settings')
def get_settings(db: DB, ctx: CTX):
    require(ctx, 'models:manage')
    org = db.get(Organization, ctx.org_id)
    rows = db.scalars(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id, ModelConfig.is_enabled.is_(True),
        ModelConfig.model_type.in_(['chat', 'embedding'])).order_by(ModelConfig.name))
    return {'summary_model_id': org.memory_summary_model_id, 'embedding_model_id': org.memory_embedding_model_id,
        'allow_shared': org.memory_allow_shared, 'models': [{'id': row.id, 'name': row.name, 'model_type': row.model_type} for row in rows]}


# 校验摘要、嵌入模型用途和服务共享限制，再更新组织路由并安排必要重建。
@router.patch('/memory/settings')
def update_settings(body: SettingsIn, request: Request, db: DB, ctx: CTX):
    require(ctx, 'models:manage')
    from app.api.models import lock_configs
    lock_configs(db, ctx)
    for model_id, kind in [(body.summary_model_id, 'chat'), (body.embedding_model_id, 'embedding')]:
        if model_id:
            model = db.get(ModelConfig, model_id)
            if not model or not model.is_enabled or model.model_type != kind:
                fail(422, 'MEMORY_MODEL_UNAVAILABLE', '请选择组织内已启用且用途匹配的模型')
            if kind == 'chat' and not body.allow_shared:
                default = db.scalar(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id,
                    ModelConfig.model_type == 'chat', ModelConfig.is_default.is_(True)))
                if default and default.base_url == model.base_url:
                    fail(422, 'MEMORY_SHARED_MODEL', '摘要模型与默认问答服务共享地址，请明确允许共享或选择独立服务')
    org = db.scalar(select(Organization).where(Organization.id == ctx.org_id).with_for_update())
    org.memory_summary_model_id, org.memory_embedding_model_id = body.summary_model_id, body.embedding_model_id
    org.memory_allow_shared = body.allow_shared
    audit(db, ctx, request, 'memory.settings', 'organization', org.id,
        {'summary_model_id': str(body.summary_model_id) if body.summary_model_id else None,
         'embedding_model_id': str(body.embedding_model_id) if body.embedding_model_id else None, 'allow_shared': body.allow_shared})
    return {'ok': True}


# 按成员、状态和搜索条件分页查询个人记忆，不暴露其他成员内容。
@router.get('/memories')
def list_memories(db: DB, ctx: CTX, status: Literal['active', 'pending'] = 'active', page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    self_access(ctx)
    pref = preferences(db, ctx.org_id, ctx.member.id)
    query = select(MemoryItem).where(MemoryItem.org_id == ctx.org_id, MemoryItem.owner_id == ctx.member.id,
        MemoryItem.memory_epoch == pref.memory_epoch, MemoryItem.status == status)
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    items = list(db.scalars(query.order_by(MemoryItem.updated_at.desc(), MemoryItem.id).offset((page-1)*page_size).limit(page_size)))
    grouped = {item.id: [] for item in items}
    if items:
        for source, title in db.execute(select(MemorySource, Conversation.title).join(Conversation,
                (Conversation.org_id == MemorySource.org_id) & (Conversation.id == MemorySource.conversation_id)).where(MemorySource.memory_id.in_(grouped))):
            grouped[source.memory_id].append({'conversation_id': source.conversation_id, 'message_id': source.message_id, 'title': title})
    return {'items': [item_dict(item, grouped[item.id]) for item in items], 'total': count, 'page': page, 'page_size': page_size}


# 校验个人管理权限后创建记忆或候选，并保留可验证的消息来源。
@router.post('/memories', status_code=201)
def save_memory(body: MemoryIn, request: Request, db: DB, ctx: CTX):
    self_access(ctx)
    item = create_item(db, ctx.org_id, ctx.member.id, body)
    audit(db, ctx, request, 'memory.create', 'memory', item.id, {'status': item.status, 'version': item.content_version})
    return item_dict(item)


# 锁定偏好、提升清空代次并忘记现有条目，阻止旧任务和旧向量回流。
@router.post('/memories/clear')
def clear_memories(request: Request, db: DB, ctx: CTX):
    self_access(ctx)
    pref = preferences(db, ctx.org_id, ctx.member.id, lock=True)
    rows = list(db.scalars(select(MemoryItem).where(MemoryItem.status.in_(['active', 'pending', 'superseded'])).with_for_update()))
    for item in rows:
        forget_item(db, item, pref)
    pref.memory_epoch += 1; changed(db, pref)
    db.execute(update(MemoryJob).where(MemoryJob.org_id == ctx.org_id, MemoryJob.owner_id == ctx.member.id,
        MemoryJob.kind.in_(['extract', 'index']), MemoryJob.status.in_(['queued', 'running'])).values(status='cancelled'))
    audit(db, ctx, request, 'memory.clear', 'membership', ctx.member.id, {'count': len(rows), 'epoch': pref.memory_epoch})
    return {'ok': True, 'count': len(rows)}


# 使用当前嵌入模型为有效条目排队重建索引，不在请求内逐条生成向量。
@router.post('/memories/reindex')
def reindex_memories(request: Request, db: DB, ctx: CTX):
    self_access(ctx)
    org = db.get(Organization, ctx.org_id)
    if not org.memory_embedding_model_id:
        fail(409, 'MEMORY_EMBEDDING_REQUIRED', '请先由管理员配置记忆嵌入模型')
    pref = preferences(db, ctx.org_id, ctx.member.id, lock=True)
    rows = list(db.scalars(select(MemoryItem).where(MemoryItem.status == 'active', MemoryItem.memory_epoch == pref.memory_epoch)))
    # 显式重试失败的索引任务，已经成功的同版本任务继续复用结果。
    db.execute(update(MemoryJob).where(MemoryJob.kind == 'index', MemoryJob.status == 'failed').values(
        status='queued', attempts=0, available_at=datetime.now(UTC)))
    for item in rows:
        queue_index(db, item)
    audit(db, ctx, request, 'memory.reindex', 'membership', ctx.member.id, {'count': len(rows)})
    return {'ok': True, 'count': len(rows)}


# 检查内容版本后更新条目和修订号，重新验证去重条件并调度向量更新。
@router.patch('/memories/{item_id}')
def edit_memory(item_id: UUID, body: MemoryUpdate, request: Request, db: DB, ctx: CTX):
    self_access(ctx)
    pref = preferences(db, ctx.org_id, ctx.member.id, lock=True)
    item = own_item(db, ctx, item_id)
    if item.content_version != body.expected_version:
        fail(409, 'MEMORY_VERSION_CONFLICT', '记忆已被修改，请刷新后重试')
    content = safe_content(body.content)
    item.fingerprint = validate_unique(db, ctx.org_id, ctx.member.id, pref, content, body.memory_key, item.id)
    item.content, item.category, item.memory_key, item.entity_key = content, body.category, body.memory_key, body.entity_key
    item.expires_at, item.status = body.expires_at, 'active' if body.confirmed else 'pending'
    item.content_version += 1; item.updated_at = datetime.now(UTC)
    changed(db, pref)
    if item.status == 'active':
        queue_index(db, item)
    audit(db, ctx, request, 'memory.update', 'memory', item.id, {'status': item.status, 'version': item.content_version})
    return item_dict(item)


# 对本人的条目执行忘记操作，擦除正文并安排向量清理。
@router.delete('/memories/{item_id}')
def delete_memory(item_id: UUID, request: Request, db: DB, ctx: CTX, version: int = Query(ge=1)):
    self_access(ctx)
    pref = preferences(db, ctx.org_id, ctx.member.id, lock=True)
    item = own_item(db, ctx, item_id)
    if item.content_version != version:
        fail(409, 'MEMORY_VERSION_CONFLICT', '记忆已变化，请刷新后重试')
    forget_item(db, item, pref)
    audit(db, ctx, request, 'memory.forget', 'memory', item.id, {'version': item.content_version})
    return {'ok': True}


# 验证会话归属后取得摘要 ORM 对象及可展示状态，供本会话读取、开关和重置操作复用。
def memory_status(db, ctx, conversation_id):
    own_conversation(db, ctx, conversation_id)
    row = conversation_state(db, ctx.org_id, ctx.member.id, conversation_id)
    return row, {key: getattr(row, key) for key in ('status', 'version', 'epoch', 'summary_text',
        'covered_until_message_id', 'covered_until_created_at', 'reset_at', 'long_term_enabled')}


# 验证会话归属后读取摘要和本会话记忆开关。
@router.get('/conversations/{conversation_id}/memory')
def get_conversation_memory(conversation_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    return memory_status(db, ctx, conversation_id)[1]


class ConversationMemoryIn(BaseModel):
    long_term_enabled: bool


# 锁定个人会话的摘要状态后更新长期记忆使用开关。
@router.patch('/conversations/{conversation_id}/memory')
def update_conversation_memory(conversation_id: UUID, body: ConversationMemoryIn, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    row, _ = memory_status(db, ctx, conversation_id)
    row.long_term_enabled = body.long_term_enabled
    if not body.long_term_enabled:
        db.execute(update(MemoryJob).where(MemoryJob.kind == 'extract', MemoryJob.payload['conversation_id'].astext == str(conversation_id),
            MemoryJob.status.in_(['queued', 'running'])).values(status='cancelled'))
    audit(db, ctx, request, 'memory.conversation.mode', 'conversation', conversation_id, body.model_dump())
    return {'ok': True}


# 更新会话重置边界和代次，使旧历史退出后续上下文但仍可查看。
@router.post('/conversations/{conversation_id}/memory/reset')
def reset_context(conversation_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    conv = own_conversation(db, ctx, conversation_id)
    db.refresh(conv, with_for_update=True)
    if db.scalar(select(Message.id).where(Message.conversation_id == conversation_id, Message.status == 'streaming').limit(1)):
        fail(409, 'CHAT_RUNNING', '请先停止当前生成，再清空上下文')
    state = conversation_state(db, ctx.org_id, ctx.member.id, conversation_id, lock=True)
    state.summary_text, state.status = '', 'empty'
    state.covered_until_message_id = state.covered_until_created_at = state.source_digest = None
    state.reset_at = datetime.now(UTC); state.epoch += 1; state.version += 1
    db.execute(update(MemoryJob).where(MemoryJob.target_id == conversation_id, MemoryJob.kind == 'summarize',
        MemoryJob.status.in_(['queued', 'running'])).values(status='cancelled'))
    audit(db, ctx, request, 'memory.context.reset', 'conversation', conversation_id, {'epoch': state.epoch})
    return {'ok': True, 'epoch': state.epoch}


# 为当前会话请求摘要刷新，保留完整轮次与版本检查，不直接同步调用模型。
@router.post('/conversations/{conversation_id}/memory/refresh')
def refresh_summary(conversation_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    own_conversation(db, ctx, conversation_id)
    org = db.get(Organization, ctx.org_id)
    if not org.memory_summary_model_id:
        fail(409, 'SUMMARY_MODEL_REQUIRED', '请先由管理员配置摘要模型')
    state = conversation_state(db, ctx.org_id, ctx.member.id, conversation_id, lock=True)
    enqueue(db, ctx.org_id, ctx.member.id, 'summarize', conversation_id, state.version, state.epoch, suffix=uuid4().hex)
    audit(db, ctx, request, 'memory.summary.refresh', 'conversation', conversation_id)
    return {'ok': True}
