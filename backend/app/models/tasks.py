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
    expert_release_id: Mapped[UUID | None] = mapped_column()
    permission_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    __tablename__ = 'task_runs'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'owner_id', 'conversation_id'], ['conversations.org_id', 'conversations.owner_id', 'conversations.id']),
        ForeignKeyConstraint(['org_id', 'model_config_id'], ['model_configs.org_id', 'model_configs.id']),
        ForeignKeyConstraint(['org_id', 'expert_release_id'], ['expert_releases.org_id', 'expert_releases.id'], name='fk_task_run_expert_release'),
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
    execution_class: Mapped[str] = mapped_column(Text, default='standard', server_default='standard')
    __table_args__ = (task_fk(), UniqueConstraint('org_id', 'run_id', name='uq_task_job_run'),
        CheckConstraint("execution_class in ('standard','code_v3')", name='ck_task_job_class'),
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


class CodePolicy(Base):
    """Provisioned by the deployment owner, never by task creation or bootstrap."""
    __tablename__ = 'task_code_policies'
    __table_args__ = (ForeignKeyConstraint(['org_id', 'model_config_id'], ['model_configs.org_id', 'model_configs.id']),)
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    model_config_id: Mapped[UUID] = mapped_column()
    enabled: Mapped[bool] = mapped_column(default=False, server_default='false')
    revision: Mapped[int] = mapped_column(BigInteger, default=1, server_default='1')


class CodeScript(Identity, Base):
    __tablename__ = 'task_code_scripts'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id', 'run_id'], ['task_runs.org_id', 'task_runs.owner_id', 'task_runs.id'],
                             ondelete='CASCADE'),
        UniqueConstraint('org_id', 'run_id', 'version', name='uq_code_script_version'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(Text)
    ciphertext: Mapped[str] = mapped_column(Text)


class TaskAction(Identity, Base):
    authorization: Mapped[dict] = mapped_column('approval_decision', JSONB, default=dict, server_default=text("'{}'::jsonb"))
    __tablename__ = 'task_actions'
    __table_args__ = (task_fk(), UniqueConstraint('org_id', 'run_id', 'position', name='uq_task_action_position'),
        UniqueConstraint('org_id', 'owner_id', 'run_id', 'id', name='uq_task_action_member_parent'),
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


class TaskSandboxAttempt(Identity, Base):
    __tablename__ = 'task_sandbox_attempts'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id', 'run_id', 'action_id'],
            ['task_actions.org_id', 'task_actions.owner_id', 'task_actions.run_id', 'task_actions.id'], ondelete='CASCADE'),
        UniqueConstraint('org_id', 'action_id', 'generation', name='uq_task_sandbox_generation'),
        Index('uq_task_sandbox_active', 'org_id', 'action_id', unique=True,
              postgresql_where=text("phase in ('created','running','sealed','unknown')")),
        Index('ix_task_sandbox_due', 'deadline', 'id'),
        CheckConstraint("phase in ('created','running','sealed','published','stopped','failed','unknown')", name='ck_task_sandbox_phase'),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    action_id: Mapped[UUID] = mapped_column()
    generation: Mapped[int] = mapped_column(Integer)
    lease_token: Mapped[UUID] = mapped_column()
    phase: Mapped[str] = mapped_column(Text, default='created')
    manifest: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SandboxWork(Identity, Base):
    """Durable close, ACK and object cleanup intents survive a deleted run."""
    __tablename__ = 'task_sandbox_work'
    __table_args__ = (
        Index('ix_sandbox_work_due', 'due_at', 'id', postgresql_where=text("kind <> 'done'")),
        Index('ix_sandbox_work_run', 'org_id', 'owner_id', 'run_id'),
        CheckConstraint("kind in ('watch','stop','ack','sweep','done')", name='ck_sandbox_work_kind'),
        CheckConstraint("upload in ('none','uploading','verified','uncertain','published','cleaned')",
                        name='ck_sandbox_upload'),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    action_id: Mapped[UUID] = mapped_column()
    manifest: Mapped[dict] = mapped_column(JSONB)
    kind: Mapped[str] = mapped_column(Text, server_default='watch')
    seq: Mapped[int] = mapped_column(Integer, server_default='0')
    upload: Mapped[str] = mapped_column(Text, server_default='none')
    receipt: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    closure: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    retries: Mapped[int] = mapped_column(Integer, server_default='0')
    last_error: Mapped[str | None] = mapped_column(Text)


class TaskMemberRun(Identity, Base):
    """一次成员文本任务，运行租约跟随父 TaskJob，结果独立持久化。"""
    __tablename__ = 'task_member_runs'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id', 'run_id', 'action_id'],
            ['task_actions.org_id', 'task_actions.owner_id', 'task_actions.run_id', 'task_actions.id'],
            name='fk_task_member_action', ondelete='CASCADE'),
        ForeignKeyConstraint(['org_id', 'member_release_id'], ['expert_releases.org_id', 'expert_releases.id'],
                             name='fk_task_member_release'),
        UniqueConstraint('org_id', 'action_id', 'step_key', name='uq_task_member_step'),
        CheckConstraint("status in ('queued','running','completed','failed','blocked','cancelled')", name='ck_task_member_status'),
        CheckConstraint('attempts between 0 and 2', name='ck_task_member_attempts'),
        Index('ix_task_members_run', 'org_id', 'owner_id', 'run_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    action_id: Mapped[UUID] = mapped_column()
    member_release_id: Mapped[UUID | None] = mapped_column()
    step_key: Mapped[str] = mapped_column(Text)
    member_key: Mapped[str] = mapped_column(Text)
    member_name: Mapped[str] = mapped_column(Text)
    dependencies: Mapped[list] = mapped_column(JSONB)
    required: Mapped[bool] = mapped_column()
    status: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    output: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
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
