"""原件与知识内容分离：知识库、原子发布版本和持久索引任务。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


class KnowledgeBase(Identity, Base):
    __tablename__ = 'knowledge_bases'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'embedding_model_id'], ['model_configs.org_id', 'model_configs.id']),
        ForeignKeyConstraint(['org_id', 'rerank_model_id'], ['model_configs.org_id', 'model_configs.id']),
        UniqueConstraint('org_id', 'id', name='uq_kb_org'),
        UniqueConstraint('org_id', 'owner_id', 'id', name='uq_kb_owner'),
        CheckConstraint("visibility in ('private','restricted','organization')", name='ck_kb_visibility'),
        CheckConstraint('chunk_size between 256 and 3000 and chunk_overlap >= 0 and chunk_overlap < chunk_size / 2', name='ck_kb_chunking'),
        Index('ix_kb_owner', 'org_id', 'owner_id', 'created_at'),
        Index('ix_kb_embedding', 'org_id', 'embedding_model_id'),
        Index('ix_kb_rerank', 'org_id', 'rerank_model_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default='', server_default='')
    visibility: Mapped[str] = mapped_column(Text, default='private', server_default='private')
    embedding_model_id: Mapped[UUID | None] = mapped_column()
    rerank_model_id: Mapped[UUID | None] = mapped_column()
    chunk_size: Mapped[int] = mapped_column(Integer, default=900, server_default='900')
    chunk_overlap: Mapped[int] = mapped_column(Integer, default=120, server_default='120')
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    acl_version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeDocument(Identity, Base):
    __tablename__ = 'knowledge_documents'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id', 'knowledge_base_id'], ['knowledge_bases.org_id', 'knowledge_bases.owner_id', 'knowledge_bases.id']),
        ForeignKeyConstraint(['org_id', 'file_id'], ['files.org_id', 'files.id']),
        UniqueConstraint('org_id', 'knowledge_base_id', 'file_id', name='uq_knowledge_document_file'),
        UniqueConstraint('org_id', 'owner_id', 'id', name='uq_knowledge_document_owner'),
        UniqueConstraint('org_id', 'id', name='uq_knowledge_document_org'),
        UniqueConstraint('org_id', 'knowledge_base_id', 'id', name='uq_knowledge_document_kb'),
        CheckConstraint("status in ('queued','running','ready','failed','deleted')", name='ck_knowledge_document_status'),
        CheckConstraint('version >= 1 and active_version >= 0 and active_version <= version', name='ck_knowledge_document_version'),
        Index('ix_knowledge_documents_kb', 'org_id', 'knowledge_base_id', 'created_at'),
        Index('ix_knowledge_documents_file', 'org_id', 'file_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    knowledge_base_id: Mapped[UUID] = mapped_column()
    file_id: Mapped[UUID] = mapped_column()
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    stage: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    active_version: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    acl_mode: Mapped[str] = mapped_column(Text, default='inherit', server_default='inherit')
    acl_version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    created_by: Mapped[UUID | None] = mapped_column()
    embedding_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    pending_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    page_count: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    error_code: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class KnowledgeChunk(Identity, Base):
    __tablename__ = 'knowledge_chunks'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'knowledge_base_id', 'document_id'], ['knowledge_documents.org_id', 'knowledge_documents.knowledge_base_id', 'knowledge_documents.id']),
        UniqueConstraint('org_id', 'document_id', 'document_version', 'position', name='uq_knowledge_chunk_position'),
        Index('ix_knowledge_chunks_scope', 'org_id', 'knowledge_base_id', 'document_id', 'document_version'))
    org_id: Mapped[UUID] = mapped_column()
    knowledge_base_id: Mapped[UUID] = mapped_column()
    document_id: Mapped[UUID] = mapped_column()
    document_version: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    chapter_path: Mapped[str] = mapped_column(Text, default='', server_default='')
    page: Mapped[int | None] = mapped_column(Integer)
    locator: Mapped[str] = mapped_column(Text, default='', server_default='')


class KnowledgeJob(Identity, Base):
    __tablename__ = 'knowledge_jobs'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'document_id'], ['knowledge_documents.org_id', 'knowledge_documents.id']),
        ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id']),
        UniqueConstraint('org_id', 'owner_id', 'request_id', 'document_id', name='uq_knowledge_job_request'),
        CheckConstraint("status in ('queued','running','succeeded','failed','cancelled')", name='ck_knowledge_job_status'),
        CheckConstraint("kind in ('index','purge')", name='ck_knowledge_job_kind'),
        Index('ix_knowledge_jobs_document', 'org_id', 'owner_id', 'document_id'),
        Index('ix_knowledge_jobs_pending', 'available_at', postgresql_where=text("status='queued'")),
        Index('ix_knowledge_jobs_lease', 'lease_until', postgresql_where=text("status='running'")),
        Index('uq_knowledge_job_active', 'org_id', 'document_id', unique=True,
              postgresql_where=text("status in ('queued','running') and kind='index'")))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    document_id: Mapped[UUID] = mapped_column()
    document_version: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[UUID] = mapped_column()
    access_protocol: Mapped[int] = mapped_column(Integer, default=2, server_default='2')
    request_digest: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text, default='index', server_default='index')
    options: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    stage: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    completed: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    total: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column()
    error_code: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
