"""组织审批、个人工作账号、一次性授权和操作回执。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


class IntegrationPolicy(Identity, Base):
    __tablename__ = 'integration_policies'
    __table_args__ = (UniqueConstraint('org_id', 'service'),)
    org_id: Mapped[UUID] = mapped_column(ForeignKey('organizations.id', ondelete='CASCADE'))
    service: Mapped[str] = mapped_column(Text)
    manifest: Mapped[str] = mapped_column(Text)
    version: Mapped[UUID]
    enabled: Mapped[bool]
    actions: Mapped[list] = mapped_column(JSONB)
    members: Mapped[list] = mapped_column(JSONB)
    models: Mapped[dict] = mapped_column(JSONB)


def owner_fk():
    return ForeignKeyConstraint(
        ['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'
    )


class IntegrationAccount(Identity, Base):
    __tablename__ = 'integration_accounts'
    __table_args__ = (owner_fk(), UniqueConstraint('org_id', 'owner_id', 'service'))
    org_id: Mapped[UUID]
    owner_id: Mapped[UUID]
    service: Mapped[str] = mapped_column(Text)
    revision: Mapped[str] = mapped_column(Text)
    binding: Mapped[UUID]
    label: Mapped[str] = mapped_column(Text)
    ciphertext: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IntegrationOperation(Identity, Base):
    __tablename__ = 'integration_operations'
    __table_args__ = (
        owner_fk(),
        UniqueConstraint('org_id', 'owner_id', 'nonce'),
    )
    org_id: Mapped[UUID]
    owner_id: Mapped[UUID]
    service: Mapped[str] = mapped_column(Text)
    revision: Mapped[str] = mapped_column(Text)
    binding: Mapped[UUID | None]
    nonce: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    ciphertext: Mapped[str | None] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    run_id: Mapped[UUID | None]
    receipt: Mapped[str | None] = mapped_column(Text)
