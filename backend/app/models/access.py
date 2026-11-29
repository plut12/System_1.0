"""定义项目组成员、知识库授权和文档权限上限的数据库映射与约束。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


class AccessGroup(Identity, Base):
    __tablename__ = 'access_groups'
    __table_args__ = (UniqueConstraint('org_id', 'id'), UniqueConstraint('org_id', 'name'),
        CheckConstraint("status in ('active','disabled')"),)
    org_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default='', server_default='')
    status: Mapped[str] = mapped_column(Text, default='active', server_default='active')
    version: Mapped[int] = mapped_column(BigInteger, default=1, server_default='1')


class KnowledgePolicyState(Base):
    __tablename__ = 'knowledge_policy_states'
    org_id: Mapped[UUID] = mapped_column(ForeignKey('organizations.id', ondelete='CASCADE'), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')


class AccessGroupMember(Base):
    __tablename__ = 'access_group_members'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'group_id'], ['access_groups.org_id', 'access_groups.id']),
        ForeignKeyConstraint(['org_id', 'membership_id'], ['memberships.org_id', 'memberships.id']),
        Index('ix_access_member_groups', 'org_id', 'membership_id', 'group_id'))
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    group_id: Mapped[UUID] = mapped_column(primary_key=True)
    membership_id: Mapped[UUID] = mapped_column(primary_key=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# 生成知识库授权与文档上限共用的主体、外键、唯一性和范围约束。
def grant_constraints(document=False):
    constraints = [ForeignKeyConstraint(['org_id', 'kb_id'], ['knowledge_bases.org_id', 'knowledge_bases.id']),
        ForeignKeyConstraint(['org_id', 'member_id'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'group_id'], ['access_groups.org_id', 'access_groups.id']),
        CheckConstraint("profile in ('retriever_v1','reader_v1','editor_v1','manager_v1')"),
        CheckConstraint('(member_id IS NOT NULL)::int + (group_id IS NOT NULL)::int + is_org::int = 1')]
    label = 'doc_cap' if document else 'kb_grant'
    target = 'document_id' if document else 'kb_id'
    constraints += [Index(f'uq_{label}_member', 'org_id', target, 'member_id', unique=True,
                         postgresql_where=text('member_id IS NOT NULL')),
                    Index(f'uq_{label}_group', 'org_id', target, 'group_id', unique=True,
                         postgresql_where=text('group_id IS NOT NULL')),
                    Index(f'ix_{label}_scope', 'org_id', target)]
    if document:
        constraints += [ForeignKeyConstraint(['org_id', 'kb_id', 'document_id'],
            ['knowledge_documents.org_id', 'knowledge_documents.knowledge_base_id', 'knowledge_documents.id']),
            CheckConstraint("not is_org and profile != 'manager_v1'")]
    else:
        constraints.append(Index('uq_kb_grant_org', 'org_id', 'kb_id', unique=True, postgresql_where=text('is_org')))
    return tuple(constraints)


class GrantColumns:
    org_id: Mapped[UUID] = mapped_column()
    kb_id: Mapped[UUID] = mapped_column()
    member_id: Mapped[UUID | None] = mapped_column()
    group_id: Mapped[UUID | None] = mapped_column()
    is_org: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    profile: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeGrant(Identity, GrantColumns, Base):
    __tablename__ = 'knowledge_base_grants'
    __table_args__ = grant_constraints()


class DocumentCap(Identity, GrantColumns, Base):
    __tablename__ = 'knowledge_document_caps'
    __table_args__ = grant_constraints(True)
    document_id: Mapped[UUID] = mapped_column()
