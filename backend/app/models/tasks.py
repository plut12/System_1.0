"""个人自规划任务：运行检查点、可领取任务、真实动作及可重放事件。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity

ACTIVE = "status in ('queued','running','waiting_input','waiting_plan','waiting_tool')"


# 用组合外键同时约束组织、成员和任务，禁止跨成员挂接动作与事件。
def task_fk():
    return ForeignKeyConstraint(['org_id', 'owner_id', 'run_id'], ['task_runs.org_id', 'task_runs.owner_id', 'task_runs.id'])


class TaskRun(Identity, Base):
    permission_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    __tablename__ = 'task_runs'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'owner_id', 'conversation_id'], ['conversations.org_id', 'conversations.owner_id', 'conversations.id']),
        ForeignKeyConstraint(['org_id', 'model_config_id'], ['model_configs.org_id', 'model_configs.id']),
        UniqueConstraint('org_id', 'owner_id', 'id', name='uq_task_run_owner'),
        UniqueConstraint('org_id', 'owner_id', 'client_request_id', name='uq_task_run_request'),
        CheckConstraint("status in ('queued','running','waiting_input','waiting_plan','waiting_tool','completed','failed','cancelled')", name='ck_task_run_status'),
        CheckConstraint('revision >= 0 and rounds >= 0 and event_sequence >= 0', name='ck_task_run_numbers'),
        CheckConstraint('execution_epoch >= 0', name='ck_task_execution_epoch'),
        Index('ix_task_runs_conversation', 'org_id', 'owner_id', 'conversation_id', 'created_at'),
        Index('ix_task_runs_model', 'org_id', 'model_config_id'),
        Index('uq_task_run_active', 'org_id', 'owner_id', 'conversation_id', unique=True, postgresql_where=text(ACTIVE)))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    model_config_id: Mapped[UUID] = mapped_column()
    client_request_id: Mapped[UUID] = mapped_column()
    request_digest: Mapped[str] = mapped_column(Text)
    model_snapshot: Mapped[dict] = mapped_column(JSONB)
    request: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    stage: Mapped[str] = mapped_column(Text, default='planning', server_default='planning')
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    execution_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    rounds: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    event_sequence: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    last_error_code: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskJob(Identity, Base):
    __tablename__ = 'task_jobs'
    __table_args__ = (task_fk(), UniqueConstraint('org_id', 'run_id', name='uq_task_job_run'),
        CheckConstraint("status in ('queued','running','waiting','succeeded','failed','cancelled')", name='ck_task_job_status'),
        CheckConstraint('attempts >= 0', name='ck_task_job_attempts'),
        Index('ix_task_jobs_owner', 'org_id', 'owner_id', 'run_id'),
        Index('ix_task_jobs_pending', 'available_at', postgresql_where=text("status='queued'")),
        Index('ix_task_jobs_lease', 'lease_until', postgresql_where=text("status='running'")))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column()


class TaskAction(Identity, Base):
    authorization: Mapped[dict] = mapped_column('approval_decision', JSONB, default=dict, server_default=text("'{}'::jsonb"))
    __tablename__ = 'task_actions'
    __table_args__ = (task_fk(), UniqueConstraint('org_id', 'run_id', 'position', name='uq_task_action_position'),
        CheckConstraint("status in ('pending','running','completed','failed','denied')", name='ck_task_action_status'),
        Index('ix_task_actions_owner', 'org_id', 'owner_id', 'run_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    arguments: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, default='pending', server_default='pending')
    result: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskEvent(Base):
    __tablename__ = 'task_events'
    __table_args__ = (task_fk(), Index('ix_task_events_owner', 'org_id', 'owner_id', 'run_id'))
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    type: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
