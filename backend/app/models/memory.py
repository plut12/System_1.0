# 定义个人记忆偏好、会话摘要、记忆条目、来源及后台任务的存储结构。
from datetime import datetime
from uuid import UUID
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.core.db import Base
from app.models.entities import Identity


# 生成个人记忆表的组织成员外键，不能把全局 users.id 当作 owner_id。
def owner_fk():
    return ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id'])


class MemoryPreferences(Base):
    __tablename__ = 'memory_preferences'
    __table_args__ = (owner_fk(), CheckConstraint('memory_epoch >= 0 and revision >= 0', name='ck_memory_preferences_version'))
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(primary_key=True)
    read_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    collect_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    memory_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationMemory(Base):
    __tablename__ = 'conversation_memory_states'
    __table_args__ = (owner_fk(),
        ForeignKeyConstraint(['org_id', 'owner_id', 'conversation_id'], ['conversations.org_id', 'conversations.owner_id', 'conversations.id']),
        ForeignKeyConstraint(['org_id', 'conversation_id', 'covered_until_message_id'], ['messages.org_id', 'messages.conversation_id', 'messages.id']),
        CheckConstraint("status in ('empty','ready','pending','stale','failed')", name='ck_summary_status'),
        CheckConstraint('version >= 0 and epoch >= 0', name='ck_summary_version'),
        Index('ix_summary_owner', 'org_id', 'owner_id'), Index('ix_summary_message', 'org_id', 'conversation_id', 'covered_until_message_id'))
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    owner_id: Mapped[UUID] = mapped_column()
    summary_text: Mapped[str] = mapped_column(Text, default='', server_default='')
    covered_until_message_id: Mapped[UUID | None] = mapped_column()
    covered_until_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_digest: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    long_term_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default='true')
    status: Mapped[str] = mapped_column(Text, default='empty', server_default='empty')
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MemoryItem(Identity, Base):
    __tablename__ = 'memory_items'
    __table_args__ = (owner_fk(), UniqueConstraint('org_id', 'owner_id', 'id', name='uq_memory_owner'),
        CheckConstraint("category in ('preference','fact','constraint','decision')", name='ck_memory_category'),
        CheckConstraint("status in ('pending','active','superseded','forgotten')", name='ck_memory_status'),
        CheckConstraint("source_kind in ('manual','message','extracted')", name='ck_memory_source_kind'),
        CheckConstraint('content_version >= 1 and memory_epoch >= 0', name='ck_memory_item_version'),
        CheckConstraint('length(content) <= 2000', name='ck_memory_content_size'),
        Index('ix_memory_owner_status', 'org_id', 'owner_id', 'status', 'updated_at'),
        Index('uq_memory_active_key', 'org_id', 'owner_id', 'memory_key', unique=True, postgresql_where=text("status = 'active' and memory_key is not null")),
        Index('uq_memory_fingerprint', 'org_id', 'owner_id', 'memory_epoch', 'fingerprint', unique=True, postgresql_where=text("status in ('active','pending')")))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    category: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    memory_key: Mapped[str | None] = mapped_column(Text)
    entity_key: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default='active', server_default='active')
    content_version: Mapped[int] = mapped_column(BigInteger, default=1, server_default='1')
    memory_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    source_kind: Mapped[str] = mapped_column(Text, default='manual', server_default='manual')
    fingerprint: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MemorySource(Identity, Base):
    __tablename__ = 'memory_sources'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id', 'memory_id'], ['memory_items.org_id', 'memory_items.owner_id', 'memory_items.id']),
        ForeignKeyConstraint(['org_id', 'owner_id', 'conversation_id'], ['conversations.org_id', 'conversations.owner_id', 'conversations.id']),
        ForeignKeyConstraint(['org_id', 'conversation_id', 'message_id'], ['messages.org_id', 'messages.conversation_id', 'messages.id']),
        UniqueConstraint('org_id', 'memory_id', 'message_id', name='uq_memory_source'),
        Index('ix_memory_source_owner', 'org_id', 'owner_id', 'memory_id'),
        Index('ix_memory_source_message', 'org_id', 'conversation_id', 'message_id'), Index('ix_memory_source_conversation', 'org_id', 'owner_id', 'conversation_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    memory_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    message_id: Mapped[UUID] = mapped_column()
    source_digest: Mapped[str] = mapped_column(Text)


class MemoryJob(Identity, Base):
    __tablename__ = 'memory_jobs'
    __table_args__ = (owner_fk(), UniqueConstraint('org_id', 'idempotency_key', name='uq_memory_job_key'),
        CheckConstraint("kind in ('summarize','extract','index','delete')", name='ck_memory_job_kind'),
        CheckConstraint("status in ('queued','running','succeeded','failed','cancelled')", name='ck_memory_job_status'),
        CheckConstraint('attempts >= 0 and target_version >= 0 and memory_epoch >= 0', name='ck_memory_job_numbers'),
        Index('ix_memory_job_pending', 'available_at', postgresql_where=text("status = 'queued'")),
        Index('ix_memory_job_lease', 'lease_until', postgresql_where=text("status = 'running'")), Index('ix_memory_job_owner', 'org_id', 'owner_id', 'target_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(Text)
    target_id: Mapped[UUID] = mapped_column()
    target_version: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    memory_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    idempotency_key: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column()
    last_error_code: Mapped[str | None] = mapped_column(Text)
