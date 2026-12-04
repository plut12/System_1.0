"""个人项目空间目录、引用和可恢复的导入清单。"""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


def owned_fk(table, column):
    return ForeignKeyConstraint(['org_id', 'owner_id', column],
        [f'{table}.org_id', f'{table}.owner_id', f'{table}.id'])


class ProjectWorkspace(Identity, Base):
    __tablename__ = 'project_workspaces'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id']),
        UniqueConstraint('org_id', 'owner_id', 'id'),
        UniqueConstraint('org_id', 'owner_id', 'client_request_id'),
        Index('uq_project_workspace_name', 'org_id', 'owner_id', 'name_key', unique=True,
              postgresql_where=text('archived_at is null')),
        Index('ix_workspace_recent', 'org_id', 'owner_id', 'last_used_at', 'id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(Text)
    name_key: Mapped[str] = mapped_column(Text)
    creation_name: Mapped[str] = mapped_column(Text)
    client_request_id: Mapped[UUID] = mapped_column()
    revision: Mapped[int] = mapped_column(BigInteger, server_default='1')
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceEntry(Identity, Base):
    __tablename__ = 'workspace_entries'
    __table_args__ = (
        owned_fk('project_workspaces', 'project_workspace_id'), owned_fk('files', 'file_id'),
        owned_fk('conversations', 'source_conversation_id'),
        ForeignKeyConstraint(['org_id', 'source_conversation_id', 'source_message_id'],
            ['messages.org_id', 'messages.conversation_id', 'messages.id']),
        UniqueConstraint('project_workspace_id', 'id'),
        ForeignKeyConstraint(['project_workspace_id', 'parent_id'],
            ['workspace_entries.project_workspace_id', 'workspace_entries.id']),
        CheckConstraint("(kind = 'folder' AND file_id IS NULL) OR (kind = 'file' AND file_id IS NOT NULL)"),
        CheckConstraint("source_message_id IS NULL OR source_conversation_id IS NOT NULL"),
        UniqueConstraint('project_workspace_id', 'publication_key'),
        Index('uq_workspace_entry_name', 'project_workspace_id', 'parent_id', 'name_key', unique=True,
            postgresql_nulls_not_distinct=True, postgresql_where=text('removed_at is null')),
        Index('ix_workspace_entry_file', 'project_workspace_id', 'file_id', postgresql_where=text('removed_at is null')))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_workspace_id: Mapped[UUID] = mapped_column()
    parent_id: Mapped[UUID | None] = mapped_column()
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    name_key: Mapped[str] = mapped_column(Text)
    relative_path: Mapped[str] = mapped_column(Text)
    file_id: Mapped[UUID | None] = mapped_column()
    source_kind: Mapped[str] = mapped_column(Text)
    source_conversation_id: Mapped[UUID | None] = mapped_column()
    source_message_id: Mapped[UUID | None] = mapped_column()
    publication_key: Mapped[str | None] = mapped_column(Text)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceImportBatch(Identity, Base):
    __tablename__ = 'workspace_import_batches'
    __table_args__ = (owned_fk('project_workspaces', 'project_workspace_id'),
        UniqueConstraint('project_workspace_id', 'client_request_id'),
        UniqueConstraint('org_id', 'owner_id', 'project_workspace_id', 'id'))
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_workspace_id: Mapped[UUID] = mapped_column()
    client_request_id: Mapped[UUID] = mapped_column()
    request_digest: Mapped[str] = mapped_column(Text)


class WorkspaceImportItem(Base):
    __tablename__ = 'workspace_import_items'
    __table_args__ = (ForeignKeyConstraint(['org_id', 'owner_id', 'project_workspace_id', 'batch_id'],
        ['workspace_import_batches.org_id', 'workspace_import_batches.owner_id', 'workspace_import_batches.project_workspace_id', 'workspace_import_batches.id']),
        ForeignKeyConstraint(['project_workspace_id', 'entry_id'], ['workspace_entries.project_workspace_id', 'workspace_entries.id']),
        CheckConstraint("status IN ('pending','completed','failed','conflict','skipped')"))
    batch_id: Mapped[UUID] = mapped_column(primary_key=True)
    item_id: Mapped[UUID] = mapped_column(primary_key=True)
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_workspace_id: Mapped[UUID] = mapped_column()
    relative_path: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(Text)
    reserved_file_id: Mapped[UUID] = mapped_column(default=uuid4)
    entry_id: Mapped[UUID | None] = mapped_column()
    status: Mapped[str] = mapped_column(Text, server_default='pending')
    error_code: Mapped[str | None] = mapped_column(Text)
