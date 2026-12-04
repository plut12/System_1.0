"""受限成员作用域内的持久文稿 Agent 运行、检查点和产物。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


# 生成组织与所有者的组合外键，保证运行数据归属真实组织成员。
def owner_fk():
    return ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id'])


# 生成组织、成员和运行的组合外键，禁止阶段、事件或产物跨所有者关联。
def run_fk():
    return ForeignKeyConstraint(['org_id', 'owner_id', 'run_id'], ['agent_runs.org_id', 'agent_runs.owner_id', 'agent_runs.id'])


class AgentRun(Identity, Base):
    workspace_snapshot: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    permission_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    __tablename__ = 'agent_runs'
    __table_args__ = (owner_fk(), UniqueConstraint('org_id', 'owner_id', 'id', name='uq_agent_run_owner'),
        UniqueConstraint('org_id', 'owner_id', 'client_request_id', name='uq_agent_run_request'),
        ForeignKeyConstraint(['org_id', 'model_config_id'], ['model_configs.org_id', 'model_configs.id']),
        ForeignKeyConstraint(['org_id', 'agent_id'], ['agents.org_id', 'agents.id'], name='fk_agent_run_definition'),
        ForeignKeyConstraint(['org_id', 'owner_id', 'conversation_id'], ['conversations.org_id', 'conversations.owner_id', 'conversations.id'], name='fk_agent_run_conversation'),
        ForeignKeyConstraint(['org_id', 'owner_id', 'project_id'], ['writing_projects.org_id', 'writing_projects.owner_id', 'writing_projects.id'], name='fk_agent_run_project'),
        CheckConstraint("status in ('queued','running','completed','failed','cancelled')", name='ck_agent_run_status'),
        CheckConstraint('agent_version >= 1 and event_sequence >= 0', name='ck_agent_run_numbers'),
        CheckConstraint('execution_epoch >= 0', name='ck_agent_execution_epoch'),
        Index('ix_agent_runs_owner_created', 'org_id', 'owner_id', 'created_at'),
        Index('ix_agent_runs_model', 'org_id', 'model_config_id'),
        Index('ix_agent_runs_definition', 'org_id', 'agent_id'),
        Index('ix_agent_runs_conversation', 'org_id', 'owner_id', 'conversation_id', 'created_at'),
        Index('ix_agent_runs_project', 'org_id', 'owner_id', 'project_id', 'created_at'),
        Index('uq_agent_run_active', 'org_id', 'owner_id', unique=True, postgresql_where=text("status in ('queued','running')")))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    agent_key: Mapped[str] = mapped_column(Text, default='manuscript', server_default='manuscript')
    agent_version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    execution_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    agent_id: Mapped[UUID | None] = mapped_column()
    definition_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    client_request_id: Mapped[UUID] = mapped_column()
    request_digest: Mapped[str] = mapped_column(Text)
    model_config_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID | None] = mapped_column()
    project_id: Mapped[UUID | None] = mapped_column()
    model_snapshot: Mapped[dict] = mapped_column(JSONB)
    brief: Mapped[dict] = mapped_column(JSONB)
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    stage: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    outline: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    draft: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    document: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    review: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    event_sequence: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    last_error_code: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentJob(Identity, Base):
    __tablename__ = 'agent_jobs'
    __table_args__ = (run_fk(), UniqueConstraint('org_id', 'run_id', name='uq_agent_job_run'),
        CheckConstraint("status in ('queued','running','succeeded','failed','cancelled')", name='ck_agent_job_status'),
        CheckConstraint('attempts >= 0', name='ck_agent_job_attempts'),
        Index('ix_agent_jobs_pending', 'available_at', postgresql_where=text("status = 'queued'")),
        Index('ix_agent_jobs_lease', 'lease_until', postgresql_where=text("status = 'running'")),
        Index('ix_agent_jobs_owner', 'org_id', 'owner_id', 'run_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column()
    last_error_code: Mapped[str | None] = mapped_column(Text)


class AgentStep(Identity, Base):
    __tablename__ = 'agent_steps'
    __table_args__ = (run_fk(), UniqueConstraint('org_id', 'run_id', 'name', name='uq_agent_step'),
        CheckConstraint("status in ('pending','running','completed','failed','cancelled')", name='ck_agent_step_status'),
        Index('ix_agent_steps_owner', 'org_id', 'owner_id', 'run_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, default='pending', server_default='pending')
    details: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentEvent( Base):
    __tablename__ = 'agent_events'
    __table_args__ = (run_fk(), Index('ix_agent_events_owner', 'org_id', 'owner_id', 'run_id'))
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    type: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentArtifact(Identity, Base):
    __tablename__ = 'agent_artifacts'
    __table_args__ = (run_fk(), UniqueConstraint('org_id', 'run_id', 'format', name='uq_agent_artifact_format'),
        ForeignKeyConstraint(['org_id', 'owner_id', 'file_id'], ['files.org_id', 'files.owner_id', 'files.id']),
        CheckConstraint("format in ('docx','pdf')", name='ck_agent_artifact_format'),
        Index('ix_agent_artifacts_file', 'org_id', 'owner_id', 'file_id'),
        Index('ix_agent_artifacts_run', 'org_id', 'owner_id', 'run_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    file_id: Mapped[UUID] = mapped_column()
    format: Mapped[str] = mapped_column(Text)
