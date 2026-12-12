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
        ForeignKeyConstraint(['org_id', 'id', 'published_release_id'],
            ['expert_releases.org_id', 'expert_releases.agent_id', 'expert_releases.id'],
            name='fk_agent_published_release', use_alter=True),
        CheckConstraint('executor_version >= 1', name='ck_agents_executor_version'),
        CheckConstraint("jsonb_typeof(tags)='array' AND jsonb_typeof(abilities)='array' AND jsonb_typeof(examples)='array'", name='ck_agents_metadata'),
    )
    published_release_id: Mapped[UUID | None] = mapped_column()
    executor_key: Mapped[str] = mapped_column(Text, default='manuscript', server_default='manuscript')
    executor_version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    subtitle: Mapped[str] = mapped_column(Text, default='', server_default='')
    category: Mapped[str] = mapped_column(Text, default='内容创作', server_default='内容创作')
    icon: Mapped[str] = mapped_column(Text, default='file-pen', server_default='file-pen')
    tags: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    abilities: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    examples: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class ExpertRelease(Identity, Base):
    """发布内容固定，撤回单独记录，历史会话可以继续读取其展示信息。"""
    __tablename__ = 'expert_releases'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'agent_id'], ['agents.org_id', 'agents.id']),
        ForeignKeyConstraint(['org_id', 'created_by'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'revoked_by'], ['memberships.org_id', 'memberships.id']),
        UniqueConstraint('org_id', 'id', name='uq_expert_release_org_id'),
        UniqueConstraint('org_id', 'agent_id', 'id', name='uq_expert_release_agent_id'),
        UniqueConstraint('org_id', 'agent_id', 'release_no', name='uq_expert_release_number'),
        UniqueConstraint('org_id', 'agent_id', 'request_id', name='uq_expert_release_request'),
        CheckConstraint('release_no >= 1 AND definition_revision >= 1', name='ck_expert_release_version'),
        CheckConstraint("jsonb_typeof(snapshot) = 'object'", name='ck_expert_release_snapshot'),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name='ck_expert_release_digest'),
        CheckConstraint('num_nonnulls(revoked_at, revoked_by, revoke_reason) IN (0, 3)', name='ck_expert_release_revoke'),
    )
    org_id: Mapped[UUID] = mapped_column()
    agent_id: Mapped[UUID] = mapped_column()
    release_no: Mapped[int] = mapped_column(Integer)
    definition_revision: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSONB, deferred=True)
    content_sha256: Mapped[str] = mapped_column(Text)
    request_id: Mapped[UUID] = mapped_column()
    created_by: Mapped[UUID] = mapped_column()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[UUID | None] = mapped_column()
    revoke_reason: Mapped[str | None] = mapped_column(Text)


class Skill(Identity, DefinitionFields, Base):
    __tablename__ = 'skills'
    __table_args__ = constraints('skills') + (
        ForeignKeyConstraint(['org_id', 'id', 'active_release_id'],
            ['skill_releases.org_id', 'skill_releases.skill_id', 'skill_releases.id'],
            name='fk_skill_active_release', use_alter=True),
        CheckConstraint('active_release_id IS NULL OR uses_releases', name='ck_skill_release_mode'),
        CheckConstraint("runtime_config IS NULL OR jsonb_typeof(runtime_config) = 'object'", name='ck_skill_runtime_config'),
        CheckConstraint("discovery_config IS NULL OR jsonb_typeof(discovery_config) = 'object'", name='ck_skill_discovery_config'),
        CheckConstraint("stage in ('planning','drafting','reviewing','custom')", name='ck_skills_stage'),
        CheckConstraint("jsonb_typeof(input_schema)='object' AND jsonb_typeof(output_schema)='object' AND jsonb_typeof(tool_names)='array' AND jsonb_typeof(required_permissions)='array'", name='ck_skills_schema'),
    )
    active_release_id: Mapped[UUID | None] = mapped_column()
    uses_releases: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    runtime_config: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    discovery_config: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    stage: Mapped[str] = mapped_column(Text, default='custom', server_default='custom')
    input_schema: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    output_schema: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    tool_names: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    required_permissions: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class SkillRelease(Identity, Base):
    __tablename__ = 'skill_releases'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id']),
        ForeignKeyConstraint(['org_id', 'created_by'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'revoked_by'], ['memberships.org_id', 'memberships.id']),
        ForeignKeyConstraint(['org_id', 'package_id'], ['capability_packages.org_id', 'capability_packages.id']),
        UniqueConstraint('org_id', 'skill_id', 'id', name='uq_skill_release_skill_id'),
        UniqueConstraint('org_id', 'skill_id', 'release_no', name='uq_skill_release_number'),
        UniqueConstraint('org_id', 'skill_id', 'request_id', name='uq_skill_release_request'),
        CheckConstraint('release_no >= 1 AND definition_revision >= 1', name='ck_skill_release_version'),
        CheckConstraint("jsonb_typeof(snapshot) = 'object'", name='ck_skill_release_snapshot'),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name='ck_skill_release_digest'),
        CheckConstraint('num_nonnulls(revoked_at, revoked_by, revoke_reason) IN (0, 3)', name='ck_skill_release_revoke'),
    )
    org_id: Mapped[UUID] = mapped_column()
    skill_id: Mapped[UUID] = mapped_column()
    release_no: Mapped[int] = mapped_column(Integer)
    definition_revision: Mapped[int] = mapped_column(Integer)
    package_id: Mapped[UUID | None] = mapped_column()
    snapshot: Mapped[dict] = mapped_column(JSONB, deferred=True)
    content_sha256: Mapped[str] = mapped_column(Text)
    request_id: Mapped[UUID] = mapped_column()
    created_by: Mapped[UUID] = mapped_column()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[UUID | None] = mapped_column()
    revoke_reason: Mapped[str | None] = mapped_column(Text)


class MemberSkillPreference(Base):
    __tablename__ = 'member_skill_preferences'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'member_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'),
        ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id'], ondelete='CASCADE'),
    )
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    member_id: Mapped[UUID] = mapped_column(primary_key=True)
    skill_id: Mapped[UUID] = mapped_column(primary_key=True)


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
