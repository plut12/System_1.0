"""管理个人记忆的创建、确认、遗忘及索引调度，通过版本标记保持缓存一致。

PostgreSQL 保存权威记录，缓存按修订版本隔离。
"""
import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import get_settings
from app.core.errors import fail
from app.integrations.cache import cache
from app.models.entities import Conversation, Message, ModelConfig, Organization, Membership, MembershipRole, RolePermission, User
from app.models.memory import ConversationMemory, MemoryItem, MemoryJob, MemoryPreferences, MemorySource


# 按组织成员生成带服务端秘密的内容指纹，支持去重和忘记后的抑制。
def fingerprint(org_id, owner_id, content):
    normalized = ' '.join(content.lower().split())
    return hmac.new(get_settings().jwt_secret.encode(), f'{org_id}:{owner_id}:{normalized}'.encode(), hashlib.sha256).hexdigest()


# 规范化记忆正文并检查长度及敏感内容边界，拒绝不适合持久记忆的输入。
def safe_content(content):
    value = content.strip()
    if not value or len(value) > 2000:
        fail(422, 'MEMORY_CONTENT_INVALID', '记忆内容需要为 1–2000 个字符')
    if re.search(r'(?i)(?:api[_ -]?key|password|密码|密钥|access[_ -]?token)\s*[:：=]|\bsk-[a-zA-Z0-9_-]{12,}|-----BEGIN .*PRIVATE KEY-----', value):
        fail(422, 'MEMORY_SECRET_REJECTED', '请勿将密码、密钥或访问令牌保存为记忆')
    return value


# 验证账号、成员及记忆权限仍有效，防止后台沿用已撤销授权。
def can_use_memory(db, org_id, owner_id):
    return bool(db.scalar(select(Membership.id).join(User, User.id == Membership.user_id).join(MembershipRole,
        (MembershipRole.org_id == Membership.org_id) & (MembershipRole.membership_id == Membership.id)).join(RolePermission,
        (RolePermission.org_id == MembershipRole.org_id) & (RolePermission.role_id == MembershipRole.role_id)).where(
            Membership.id == owner_id, Membership.org_id == org_id, Membership.status == 'active', User.is_active.is_(True),
            RolePermission.permission_code == 'memory:use').limit(1)))


# 读取或建立成员默认偏好；长期读取和候选收集默认关闭。
def preferences(db, org_id, owner_id, *, lock=False):
    db.execute(insert(MemoryPreferences).values(org_id=org_id, owner_id=owner_id).on_conflict_do_nothing())
    return db.scalar(select(MemoryPreferences).where(MemoryPreferences.org_id == org_id,
        MemoryPreferences.owner_id == owner_id).with_for_update() if lock else
        select(MemoryPreferences).where(MemoryPreferences.org_id == org_id, MemoryPreferences.owner_id == owner_id))


# 读取或建立本人成员会话的摘要状态，保持与会话所有者一致。
def conversation_state(db, org_id, owner_id, conversation_id, *, lock=False):
    db.execute(insert(ConversationMemory).values(org_id=org_id, owner_id=owner_id, conversation_id=conversation_id).on_conflict_do_nothing())
    query = select(ConversationMemory).where(ConversationMemory.org_id == org_id,
        ConversationMemory.conversation_id == conversation_id, ConversationMemory.owner_id == owner_id)
    return db.scalar(query.with_for_update() if lock else query)


# 按组织幂等键建立持久记忆任务，载荷只保存引用和版本等元数据。
def enqueue(db, org_id, owner_id, kind, target, version, epoch, *, payload=None, suffix=''):
    key = f'{kind}:{target}:{version}:{epoch}:{suffix}'
    db.execute(insert(MemoryJob).values(id=uuid4(), org_id=org_id, owner_id=owner_id, kind=kind,
        target_id=target, target_version=version, memory_epoch=epoch, payload=payload or {},
        idempotency_key=key).on_conflict_do_nothing(constraint='uq_memory_job_key'))
    try:
        # 通知只负责唤醒消费者，事务回滚或通知丢失都不会凭空创建或丢失任务。
        cache.xadd('hg:v1:memory-events', {'wake': '1'}, maxlen=1000, approximate=True)
    except RedisError:
        pass


# 递增个人偏好修订号并更新时间，使后续读取不会沿用旧状态缓存。
def changed(db, pref):
    pref.revision += 1
    pref.updated_at = datetime.now(UTC)


# 为嵌入模型配置生成稳定索引身份，用于选择兼容的个人向量集合。
def profile_for(model):
    # 可编辑的模型参数也计入标识，同一配置变更后使用新的向量空间。
    return hashlib.sha256(json.dumps([str(model.id), model.provider, model.base_url,
        model.model_name, model.updated_at.timestamp(), 'memory-v1'], ensure_ascii=False).encode()).hexdigest()


# 为当前有效记忆版本排队索引任务，未配置合法嵌入模型时不伪造完成状态。
def queue_index(db, item):
    org = db.get(Organization, item.org_id)
    model = db.get(ModelConfig, org.memory_embedding_model_id) if org.memory_embedding_model_id else None
    if model and model.is_enabled and model.model_type == 'embedding':
        enqueue(db, item.org_id, item.owner_id, 'index', item.id, item.content_version, item.memory_epoch,
                payload={'model_id': str(model.id)}, suffix=profile_for(model))


# 验证来源是本人成员会话内的纯文本用户消息，不能借消息 ID 引用他人内容。
def source_message(db, org_id, owner_id, message_id):
    message = db.scalar(select(Message).join(Conversation, (Conversation.org_id == Message.org_id) &
        (Conversation.id == Message.conversation_id)).where(Message.id == message_id, Message.org_id == org_id,
        Conversation.owner_id == owner_id, Conversation.archived_at.is_(None), Message.role == 'user'))
    if message is None:
        fail(404, 'NOT_FOUND', '来源消息不存在')
    return message


# 检查有效记忆键和内容指纹重复，同时尊重已经忘记的来源抑制记录。
def validate_unique(db, org_id, owner_id, pref, content, key, exclude=None):
    query = select(MemoryItem).where(MemoryItem.org_id == org_id, MemoryItem.owner_id == owner_id,
        MemoryItem.memory_epoch == pref.memory_epoch, MemoryItem.status.in_(['active', 'pending']))
    if exclude:
        query = query.where(MemoryItem.id != exclude)
    rows = db.scalars(query)
    digest = fingerprint(org_id, owner_id, content)
    for row in rows:
        if row.fingerprint == digest:
            fail(409, 'MEMORY_DUPLICATE', '相同记忆已经存在，请在列表中确认或编辑')
        if key and row.memory_key == key and row.status == 'active':
            fail(409, 'MEMORY_KEY_CONFLICT', '同名偏好已有生效值，请编辑原条目以明确替换')
    return digest


# 建立手工、消息或提取记忆，保留来源、代次及版本，再安排必要向量索引。
def create_item(db, org_id, owner_id, body, *, extracted=False):
    pref = preferences(db, org_id, owner_id, lock=True)
    if extracted and body.message_id and db.scalar(select(MemorySource.id).join(MemoryItem,
            (MemoryItem.org_id == MemorySource.org_id) & (MemoryItem.id == MemorySource.memory_id)).where(
                MemorySource.message_id == body.message_id, MemoryItem.status == 'forgotten').limit(1)):
        return None
    if db.scalar(select(func.count()).select_from(MemoryItem).where(MemoryItem.org_id == org_id,
            MemoryItem.owner_id == owner_id, MemoryItem.status.in_(['active', 'pending']))) >= 100:
        fail(409, 'MEMORY_LIMIT', '当前最多保留 100 条生效或待确认记忆，请先整理已有条目')
    content = safe_content(body.content)
    digest = validate_unique(db, org_id, owner_id, pref, content, body.memory_key)
    source = source_message(db, org_id, owner_id, body.message_id) if body.message_id else None
    if source and content not in source.content:
        fail(422, 'MEMORY_SOURCE_MISMATCH', '从消息保存时请选择原文内容；改写内容请使用手动添加')
    if extracted and db.scalar(select(MemoryItem.id).where(MemoryItem.org_id == org_id,
            MemoryItem.owner_id == owner_id, MemoryItem.fingerprint == digest, MemoryItem.status == 'forgotten')):
        return None  # 用户已遗忘的来源不能通过再次提取而自动恢复。
    item = MemoryItem(id=uuid4(), org_id=org_id, owner_id=owner_id, content=content,
        category=body.category, memory_key=body.memory_key, entity_key=body.entity_key,
        expires_at=body.expires_at, fingerprint=digest, memory_epoch=pref.memory_epoch,
        status='pending' if extracted or not body.confirmed else 'active',
        source_kind='extracted' if extracted else 'message' if source else 'manual')
    db.add(item); db.flush()
    if source:
        db.add(MemorySource(org_id=org_id, owner_id=owner_id, memory_id=item.id,
            conversation_id=source.conversation_id, message_id=source.id,
            source_digest=hashlib.sha256(source.content.encode()).hexdigest()))
    changed(db, pref)
    if item.status == 'active':
        queue_index(db, item)
    return item


# 擦除正文和可检索标签并提升内容版本，排队清理向量，保留最小抑制依据。
def forget_item(db, item, pref):
    item.status, item.content, item.memory_key, item.entity_key = 'forgotten', '', None, None
    item.content_version += 1
    item.updated_at = datetime.now(UTC)
    changed(db, pref)
    enqueue(db, item.org_id, item.owner_id, 'delete', item.id, item.content_version, item.memory_epoch)


# 输出个人记忆可展示字段，内部指纹与任务控制数据不对外暴露。
def item_dict(item, sources=()):
    return {key: getattr(item, key) for key in ('id', 'category', 'content', 'memory_key', 'entity_key', 'status',
        'content_version', 'source_kind', 'expires_at', 'created_at', 'updated_at')} | {'sources': list(sources)}


# 筛选本人当前有效且未过期的记忆，按偏好或实体标签提供上下文候选。
def active_items(db, org_id, owner_id, pref):
    key = f'hg:v1:memory:{org_id}:{owner_id}:{pref.memory_epoch}:{pref.revision}'
    try:
        value = cache.get(key)
        if value:
            return json.loads(value)
    except (RedisError, ValueError, TypeError):
        pass
    rows = db.scalars(select(MemoryItem).where(MemoryItem.org_id == org_id, MemoryItem.owner_id == owner_id,
        MemoryItem.status == 'active', MemoryItem.memory_epoch == pref.memory_epoch).order_by(MemoryItem.updated_at.desc()).limit(100))
    values = [{'id': str(row.id), 'content': row.content, 'category': row.category, 'entity_key': row.entity_key,
        'version': row.content_version, 'expires_at': row.expires_at.isoformat() if row.expires_at else None} for row in rows]
    try:
        cache.setex(key, 300, json.dumps(values, ensure_ascii=False))
    except RedisError:
        pass
    return values
