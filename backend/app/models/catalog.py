"""定义组织内的 Agent、Skill、二者的关联和个人能力库的数据库映射。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity
from app.models.capability_packages import CapabilityPackage  # noqa: F401


# 复用定义表的组织唯一键、管理员来源外键、版本检查和目录查询索引。
def constraints(table):
    return (
        UniqueConstraint('org_id', 'id', name=f'uq_{table}_org_id'),
        UniqueConstraint('org_id', 'key', name=f'uq_{table}_key'),
        ForeignKeyConstraint(['org_id', 'created_by'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'updated_by'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'package_id'], ['capability_packages.org_id', 'capability_packages.id'], name=f'fk_{table}_package'),
        CheckConstraint('(package_id IS NULL) = (source_name IS NULL)', name=f'ck_{table}_package_source'),
        CheckConstraint("key ~ '^[a-z][a-z0-9_-]{1,63}$'", name=f'ck_{table}_key'),
        CheckConstraint('version >= 1', name=f'ck_{table}_version'),
        CheckConstraint('length(name) between 1 and 64', name=f'ck_{table}_name'),
        Index(f'ix_{table}_created_by', 'org_id', 'created_by'),
        Index(f'ix_{table}_updated_by', 'org_id', 'updated_by'),
        Index(f'ix_{table}_package', 'org_id', 'package_id'),
        Index(f'ix_{table}_catalog', 'org_id', 'is_visible', 'is_enabled', postgresql_where=text('deleted_at is null')),
    )


class DefinitionFields:
    org_id: Mapped[UUID] = mapped_column(ForeignKey('organizations.id'))
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default='', server_default='')
    instructions: Mapped[str] = mapped_column(Text, default='', server_default='')
    version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    is_visible: Mapped[bool] = mapped_column(Boolean, default=True, server_default='true')
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    created_by: Mapped[UUID | None] = mapped_column()
    updated_by: Mapped[UUID | None] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    package_id: Mapped[UUID | None] = mapped_column()
    source_name: Mapped[str | None] = mapped_column(Text)


class Agent(Identity, DefinitionFields, Base):
    __tablename__ = 'agents'
    __table_args__ = constraints('agents') + (
        CheckConstraint('executor_version >= 1', name='ck_agents_executor_version'),
        CheckConstraint("jsonb_typeof(tags)='array' AND jsonb_typeof(abilities)='array' AND jsonb_typeof(examples)='array'", name='ck_agents_metadata'),
    )
    executor_key: Mapped[str] = mapped_column(Text, default='manuscript', server_default='manuscript')
    executor_version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    subtitle: Mapped[str] = mapped_column(Text, default='', server_default='')
    category: Mapped[str] = mapped_column(Text, default='内容创作', server_default='内容创作')
    icon: Mapped[str] = mapped_column(Text, default='file-pen', server_default='file-pen')
    tags: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    abilities: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    examples: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class Skill(Identity, DefinitionFields, Base):
    __tablename__ = 'skills'
    __table_args__ = constraints('skills') + (
        CheckConstraint("stage in ('planning','drafting','reviewing','custom')", name='ck_skills_stage'),
        CheckConstraint("jsonb_typeof(input_schema)='object' AND jsonb_typeof(output_schema)='object' AND jsonb_typeof(tool_names)='array' AND jsonb_typeof(required_permissions)='array'", name='ck_skills_schema'),
    )
    stage: Mapped[str] = mapped_column(Text, default='custom', server_default='custom')
    input_schema: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    output_schema: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    tool_names: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    required_permissions: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class AgentSkill(Base):
    __tablename__ = 'agent_skills'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'agent_id'], ['agents.org_id', 'agents.id']),
        ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id']),
        UniqueConstraint('org_id', 'agent_id', 'position', name='uq_agent_skill_position'),
        CheckConstraint('position >= 0 and position < 20', name='ck_agent_skill_position'),
        Index('ix_agent_skills_skill', 'org_id', 'skill_id'),
    )
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(primary_key=True)
    skill_id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(Integer)


class CapabilityLibrary(Identity, Base):
    """指向共享定义的个人收藏；收藏操作本身不会授予执行权限。"""
    __tablename__ = 'capability_library'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'),
        ForeignKeyConstraint(['org_id', 'agent_id'], ['agents.org_id', 'agents.id']),
        ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id']),
        CheckConstraint('num_nonnulls(agent_id, skill_id) = 1', name='ck_capability_library_target'),
        CheckConstraint('added_version >= 1', name='ck_capability_library_version'),
        Index('uq_capability_library_agent', 'org_id', 'owner_id', 'agent_id', unique=True, postgresql_where=text('agent_id IS NOT NULL')),
        Index('uq_capability_library_skill', 'org_id', 'owner_id', 'skill_id', unique=True, postgresql_where=text('skill_id IS NOT NULL')),
        Index('ix_capability_library_agent', 'org_id', 'agent_id'),
        Index('ix_capability_library_skill', 'org_id', 'skill_id'),
        Index('ix_capability_library_owner', 'org_id', 'owner_id', 'created_at'),
    )
    org_id: Mapped[UUID] = mapped_column(ForeignKey('organizations.id'))
    owner_id: Mapped[UUID] = mapped_column()
    agent_id: Mapped[UUID | None] = mapped_column()
    skill_id: Mapped[UUID | None] = mapped_column()
    added_version: Mapped[int] = mapped_column(Integer)
