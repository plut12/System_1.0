"""定义组织导入的能力包记录，用于保存原始归档及其来源信息。"""
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, LargeBinary, Text, UniqueConstraint, text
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
