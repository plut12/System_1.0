"""能力中心的编排版本。版本和明细只追加，切换指针是唯一的发布动作。"""
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


class Revision(Identity, Base):
    __tablename__ = 'catalog_revisions'
    org_id: Mapped[UUID] = mapped_column(ForeignKey('organizations.id', ondelete='CASCADE'))
    module: Mapped[str] = mapped_column(Text)
    base_revision_id: Mapped[UUID | None]
    version: Mapped[int | None]  # NULL 是未发布的草稿快照
    mode: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[UUID]
    request_id: Mapped[UUID | None]
    reason: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint('org_id', 'module', 'id'), UniqueConstraint('org_id', 'id'),
        UniqueConstraint('org_id', 'module', 'version'), UniqueConstraint('org_id', 'module', 'request_id'),
        ForeignKeyConstraint(['org_id', 'module', 'base_revision_id'],
                             ['catalog_revisions.org_id', 'catalog_revisions.module', 'catalog_revisions.id']),
        CheckConstraint("module IN ('agents','skills','tools') AND mode IN ('default','custom')"),
        CheckConstraint("(version IS NULL) = (request_id IS NULL) AND version > 0"),
    )


class LayoutHead(Base):
    __tablename__ = 'catalog_layouts'
    org_id: Mapped[UUID] = mapped_column(ForeignKey('organizations.id', ondelete='CASCADE'), primary_key=True)
    module: Mapped[str] = mapped_column(Text, primary_key=True)
    current_revision_id: Mapped[UUID | None]
    draft_revision_id: Mapped[UUID | None]
    draft_version: Mapped[int] = mapped_column(default=0)
    __table_args__ = tuple(
        ForeignKeyConstraint(['org_id', 'module', pointer],
                             ['catalog_revisions.org_id', 'catalog_revisions.module', 'catalog_revisions.id'])
        for pointer in ('current_revision_id', 'draft_revision_id')
    )


class Block(Base):
    __tablename__ = 'catalog_blocks'
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision_id: Mapped[UUID] = mapped_column(primary_key=True)
    block_id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int]
    surface: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    settings: Mapped[dict] = mapped_column(JSONB)
    __table_args__ = (
        UniqueConstraint('org_id', 'revision_id', 'position'),
        ForeignKeyConstraint(['org_id', 'revision_id'], ['catalog_revisions.org_id', 'catalog_revisions.id'],
                             ondelete='CASCADE'),
    )


class BlockItem(Base):
    __tablename__ = 'catalog_block_items'
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision_id: Mapped[UUID] = mapped_column(primary_key=True)
    block_id: Mapped[UUID] = mapped_column(primary_key=True)
    target_key: Mapped[str] = mapped_column(Text, primary_key=True)
    position: Mapped[int]
    pinned: Mapped[bool]
    note: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint('org_id', 'revision_id', 'block_id', 'position'),
        ForeignKeyConstraint(['org_id', 'revision_id', 'block_id'],
                             ['catalog_blocks.org_id', 'catalog_blocks.revision_id', 'catalog_blocks.block_id'],
                             ondelete='CASCADE'),
    )
