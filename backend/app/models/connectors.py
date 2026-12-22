"""设备只持有一个项目绑定的凭据，目录清单独立于已读取的文件版本。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity
from app.models.workspaces import owned_fk


class ConnectorBinding(Identity, Base):
    __tablename__ = 'connector_bindings'
    __table_args__ = (
        owned_fk('project_workspaces', 'project_workspace_id'),
        UniqueConstraint('org_id', 'owner_id', 'project_workspace_id', 'id'),
        UniqueConstraint('pair_digest'), UniqueConstraint('token_digest'),
        CheckConstraint("status in ('pairing','connected','revoked')"),
        Index('uq_connector_bound_workspace', 'project_workspace_id', unique=True,
              postgresql_where=text("status <> 'revoked'")))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_workspace_id: Mapped[UUID] = mapped_column()
    status: Mapped[str] = mapped_column(Text)
    pair_digest: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    token_digest: Mapped[str | None] = mapped_column(Text)
    device_id: Mapped[UUID | None] = mapped_column()
    root_id: Mapped[UUID | None] = mapped_column()
    device_name: Mapped[str | None] = mapped_column(Text)
    create_only: Mapped[bool] = mapped_column(Boolean, server_default='false')
    root_name: Mapped[str | None] = mapped_column(Text)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def binding_fk():
    return ForeignKeyConstraint(['org_id', 'owner_id', 'project_workspace_id', 'binding_id'],
        ['connector_bindings.org_id', 'connector_bindings.owner_id', 'connector_bindings.project_workspace_id', 'connector_bindings.id'])


class ConnectorNode(Identity, Base):
    __tablename__ = 'connector_nodes'
    __table_args__ = (binding_fk(), UniqueConstraint('binding_id', 'path_key'), UniqueConstraint('binding_id', 'id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_workspace_id: Mapped[UUID] = mapped_column()
    binding_id: Mapped[UUID] = mapped_column()
    relative_path: Mapped[str] = mapped_column(Text)
    path_key: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(Text)
    present: Mapped[bool] = mapped_column(Boolean, server_default='true')


class ConnectorJob(Identity, Base):
    __tablename__ = 'connector_jobs'
    __table_args__ = (binding_fk(),
        ForeignKeyConstraint(['binding_id', 'node_id'], ['connector_nodes.binding_id', 'connector_nodes.id']),
        owned_fk('files', 'file_id'),
        ForeignKeyConstraint(['project_workspace_id', 'entry_id'], ['workspace_entries.project_workspace_id', 'workspace_entries.id']),
        UniqueConstraint('binding_id', 'operation_key'),
        CheckConstraint("kind in ('read','write')"),
        CheckConstraint("status in ('pending','synced','conflict','failed','cancelled')"),
        CheckConstraint("delivery_mode = 'standard' OR (delivery_mode = 'create_only' AND kind = 'write' AND base_sha256 IS NULL)",
                        name='ck_connector_delivery_mode'),
        Index('ix_connector_jobs_queue', 'binding_id', 'status', 'created_at', 'id'),
        Index('ix_connector_object_cleanup', 'updated_at', 'id',
              postgresql_where=text("kind='read' AND file_id IS NULL")))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_workspace_id: Mapped[UUID] = mapped_column()
    binding_id: Mapped[UUID] = mapped_column()
    node_id: Mapped[UUID | None] = mapped_column()
    entry_id: Mapped[UUID | None] = mapped_column()
    file_id: Mapped[UUID | None] = mapped_column()
    operation_key: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    delivery_mode: Mapped[str] = mapped_column(Text, server_default='standard')
    status: Mapped[str] = mapped_column(Text, server_default='pending')
    relative_path: Mapped[str] = mapped_column(Text)
    actual_path: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    base_sha256: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    object_cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
