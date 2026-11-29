"""定义私有评测题库、运行、试次、事件和人工复核记录的数据库映射。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


# 将评测记录的所有者绑定到同一组织的成员，以数据库外键落实组织边界。
def owner_fk():
    return ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id'])


# 用组织、所有者和运行标识构造复合外键，保证试次数据归属同一评测运行。
def run_fk():
    return ForeignKeyConstraint(['org_id', 'owner_id', 'run_id'], ['eval_runs.org_id', 'eval_runs.owner_id', 'eval_runs.id'])


class EvaluationDataset(Identity, Base):
    __tablename__ = 'eval_datasets'
    __table_args__ = (owner_fk(), UniqueConstraint('org_id', 'owner_id', 'id'),
        UniqueConstraint('org_id', 'owner_id', 'series_id', 'version'),
        CheckConstraint('version > 0'), Index('ix_eval_dataset_owner', 'org_id', 'owner_id', 'created_at'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    series_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default='')
    manifest_hash: Mapped[str] = mapped_column(Text)
    cases: Mapped[list] = mapped_column(JSONB)
    grader_version: Mapped[str] = mapped_column(Text)


class EvaluationRun(Identity, Base):
    __tablename__ = 'eval_runs'
    __table_args__ = (owner_fk(), UniqueConstraint('org_id', 'owner_id', 'id'),
        UniqueConstraint('org_id', 'owner_id', 'client_request_id'),
        ForeignKeyConstraint(['org_id', 'owner_id', 'dataset_id'], ['eval_datasets.org_id', 'eval_datasets.owner_id', 'eval_datasets.id']),
        ForeignKeyConstraint(['org_id', 'owner_id', 'baseline_id'], ['eval_runs.org_id', 'eval_runs.owner_id', 'eval_runs.id']),
        CheckConstraint("status IN ('queued','running','completed','failed','cancelled')"),
        CheckConstraint("verdict IN ('pending','pending_review','pass','fail','incomplete')"),
        Index('ix_eval_runs_owner', 'org_id', 'owner_id', 'created_at'),
        Index('ix_eval_baselines', 'org_id', 'owner_id', 'dataset_id', postgresql_where=text('is_baseline')))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    client_request_id: Mapped[UUID] = mapped_column()
    request_digest: Mapped[str] = mapped_column(Text)
    dataset_id: Mapped[UUID] = mapped_column()
    baseline_id: Mapped[UUID | None] = mapped_column()
    agent_id: Mapped[UUID] = mapped_column()
    model_id: Mapped[UUID] = mapped_column()
    execution_epoch: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    config: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, default='queued')
    verdict: Mapped[str] = mapped_column(Text, default='pending')
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvaluationTrial(Identity, Base):
    __tablename__ = 'eval_trials'
    __table_args__ = (run_fk(), UniqueConstraint('org_id', 'owner_id', 'id'),
        UniqueConstraint('run_id', 'case_id', 'trial_index'),
        CheckConstraint("status IN ('queued','running','completed','failed','cancelled')"),
        Index('ix_eval_trials_run', 'org_id', 'owner_id', 'run_id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    case_id: Mapped[str] = mapped_column(Text)
    trial_index: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, default='queued')
    outcome: Mapped[str | None] = mapped_column(Text)
    output: Mapped[str] = mapped_column(Text, default='')
    artifacts: Mapped[list] = mapped_column(JSONB, default=list)
    grades: Mapped[list] = mapped_column(JSONB, default=list)
    usage: Mapped[dict] = mapped_column(JSONB, default=dict)
    error_code: Mapped[str | None] = mapped_column(Text)
    event_sequence: Mapped[int] = mapped_column(Integer, default=0)
    review_revision: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvaluationJob(Identity, Base):
    __tablename__ = 'eval_jobs'
    __table_args__ = (run_fk(),
        ForeignKeyConstraint(['org_id', 'owner_id', 'trial_id'], ['eval_trials.org_id', 'eval_trials.owner_id', 'eval_trials.id']),
        UniqueConstraint('trial_id'), CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled')"),
        Index('ix_eval_jobs_pending', 'available_at', postgresql_where=text("status='queued'")),
        Index('ix_eval_jobs_lease', 'lease_until', postgresql_where=text("status='running'")))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    trial_id: Mapped[UUID] = mapped_column()
    status: Mapped[str] = mapped_column(Text, default='queued')
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column()


class EvaluationEvent(Base):
    __tablename__ = 'eval_events'
    __table_args__ = (run_fk(),
        ForeignKeyConstraint(['org_id', 'owner_id', 'trial_id'], ['eval_trials.org_id', 'eval_trials.owner_id', 'eval_trials.id']))
    trial_id: Mapped[UUID] = mapped_column(primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    type: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvaluationReview(Identity, Base):
    __tablename__ = 'eval_reviews'
    __table_args__ = (run_fk(),
        ForeignKeyConstraint(['org_id', 'owner_id', 'trial_id'], ['eval_trials.org_id', 'eval_trials.owner_id', 'eval_trials.id']),
        UniqueConstraint('trial_id', 'revision'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    trial_id: Mapped[UUID] = mapped_column()
    revision: Mapped[int] = mapped_column(Integer)
    decision: Mapped[str] = mapped_column(Text)
    scores: Mapped[dict] = mapped_column(JSONB)
    comment: Mapped[str] = mapped_column(Text)


TABLES = (EvaluationDataset, EvaluationRun, EvaluationTrial, EvaluationJob, EvaluationEvent, EvaluationReview)
