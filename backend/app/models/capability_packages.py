"""定义组织导入的能力包记录，用于保存原始归档及其来源信息。"""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, LargeBinary, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


class CapabilityPackage(Identity, Base):
    __tablename__ = 'capability_packages'
    __table_args__ = (
        UniqueConstraint('org_id', 'id', name='uq_capability_package_org_id'),
        UniqueConstraint('org_id', 'namespace', name='uq_capability_package_namespace'),
        ForeignKeyConstraint(['org_id', 'created_by'], ['memberships.org_id', 'memberships.id']),
        CheckConstraint("namespace ~ '^[a-z][a-z0-9-]{1,23}$'", name='ck_capability_package_namespace'),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name='ck_capability_package_sha256'),
        CheckConstraint("kind in ('agent','team','skill')", name='ck_capability_package_kind'),
        CheckConstraint('length(name) between 1 and 128 and length(version) between 1 and 64', name='ck_capability_package_labels'),
        CheckConstraint("jsonb_typeof(manifest)='object' and jsonb_typeof(files)='object' and jsonb_typeof(warnings)='array' and jsonb_typeof(blockers)='array'", name='ck_capability_package_json'),
        CheckConstraint('octet_length(archive_data) <= 16777216', name='ck_capability_package_size'),
        Index('ix_capability_packages_created_by', 'org_id', 'created_by'),
        Index('ix_capability_packages_created', 'org_id', 'created_at'),
    )
    org_id: Mapped[UUID] = mapped_column(ForeignKey('organizations.id'))
    namespace: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    manifest: Mapped[dict] = mapped_column(JSONB)
    files: Mapped[dict] = mapped_column(JSONB)
    warnings: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    blockers: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    archive_data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_by: Mapped[UUID] = mapped_column()


class ImportedExpertFolder(Identity, Base):
    """One stable local editor binding and one durable pending write per entry agent."""
    __tablename__ = 'imported_expert_folders'
    __table_args__ = (
        UniqueConstraint('org_id', 'agent_id'),
        UniqueConstraint('org_id', 'folder_key'),
        ForeignKeyConstraint(['org_id', 'agent_id'], ['agents.org_id', 'agents.id'], ondelete='CASCADE'),
        ForeignKeyConstraint(['org_id', 'original_package_id'], ['capability_packages.org_id', 'capability_packages.id']),
        ForeignKeyConstraint(['org_id', 'base_package_id'], ['capability_packages.org_id', 'capability_packages.id']),
        CheckConstraint("folder_key ~ '^[a-z][a-z0-9_-]{1,63}$'"),
        CheckConstraint("state in ('queued','ready','failed','conflict')"),
        Index('ix_imported_folder_queue', 'org_id', 'state', 'created_at'),
    )
    org_id: Mapped[UUID]
    agent_id: Mapped[UUID]
    folder_key: Mapped[str] = mapped_column(Text)
    original_package_id: Mapped[UUID]
    base_package_id: Mapped[UUID]
    job_id: Mapped[UUID] = mapped_column(default=uuid4)
    state: Mapped[str] = mapped_column(Text, default='queued')
    error: Mapped[str] = mapped_column(Text, default='')
    tree_digest: Mapped[str] = mapped_column(Text)
    initial_definition: Mapped[dict] = mapped_column(JSONB, deferred=True)
    baseline: Mapped[dict] = mapped_column(JSONB, deferred=True)
    last_publish: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text('now()'), onupdate=text('now()'))
