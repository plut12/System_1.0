# 定义组织、账号权限、模型配置、文件、会话和日志等核心业务实体的 ORM 映射。
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, Float, ForeignKey,
                        ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint, func, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Identity:
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Organization(Identity, Base):
    __tablename__ = "organizations"
    slug: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    execution_policy: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    execution_policy_revision: Mapped[int] = mapped_column(BigInteger, default=1, server_default='1')
    memory_summary_model_id: Mapped[UUID | None] = mapped_column()
    memory_embedding_model_id: Mapped[UUID | None] = mapped_column()
    memory_allow_shared: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    __table_args__ = (
        ForeignKeyConstraint(['id', 'memory_summary_model_id'], ['model_configs.org_id', 'model_configs.id'], name='fk_org_memory_summary', use_alter=True),
        ForeignKeyConstraint(['id', 'memory_embedding_model_id'], ['model_configs.org_id', 'model_configs.id'], name='fk_org_memory_embedding', use_alter=True),
        Index('ix_org_memory_summary', 'memory_summary_model_id'), Index('ix_org_memory_embedding', 'memory_embedding_model_id'))


class User(Identity, Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("username = lower(username)", name="ck_username_normalized"),)
    username: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    auth_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class Membership(Identity, Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("org_id", "user_id"), UniqueConstraint("org_id", "id"),
                     CheckConstraint("status in ('active','disabled')", name="ck_membership_status"),
                     CheckConstraint("execution_epoch >= 0", name="ck_membership_execution_epoch"),
                     CheckConstraint("display_name IS NULL OR (display_name = btrim(display_name) AND char_length(display_name) BETWEEN 1 AND 64)", name="ck_member_display_name"),
                     Index("ix_memberships_user_id", "user_id"))
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")
    authz_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    display_name: Mapped[str | None] = mapped_column(Text)
    execution_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    chat_upload_to_space: Mapped[bool] = mapped_column(Boolean, server_default='false')
    chat_read_attachments: Mapped[bool] = mapped_column(Boolean, server_default='false')


class Role(Identity, Base):
    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("org_id", "code"), UniqueConstraint("org_id", "id"),
                     CheckConstraint("revision >= 1", name="ck_role_revision"))
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), index=True)
    code: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class Permission(Base):
    __tablename__ = "permissions"
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    module: Mapped[str] = mapped_column(Text)


class RolePermission(Base):
    __tablename__ = "role_permissions"
    __table_args__ = (ForeignKeyConstraint(["org_id", "role_id"], ["roles.org_id", "roles.id"]),
                     Index("ix_role_permissions_permission", "permission_code"))
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    role_id: Mapped[UUID] = mapped_column(primary_key=True)
    permission_code: Mapped[str] = mapped_column(ForeignKey("permissions.code"), primary_key=True)


class MembershipRole(Base):
    __tablename__ = "membership_roles"
    __table_args__ = (ForeignKeyConstraint(["org_id", "membership_id"], ["memberships.org_id", "memberships.id"]),
                     ForeignKeyConstraint(["org_id", "role_id"], ["roles.org_id", "roles.id"]),
                     Index("ix_membership_roles_role", "org_id", "role_id"))
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    membership_id: Mapped[UUID] = mapped_column(primary_key=True)
    role_id: Mapped[UUID] = mapped_column(primary_key=True)


class AuthSession(Identity, Base):
    __tablename__ = "auth_sessions"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_auth_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class ModelConfig(Identity, Base):
    __tablename__ = "model_configs"
    __table_args__ = (
        CheckConstraint("model_type in ('chat','embedding','rerank')", name="ck_model_config_type"),
        CheckConstraint("provider in ('ollama','api')", name="ck_model_config_provider"),
        CheckConstraint("temperature >= 0 and temperature <= 2", name="ck_model_temperature"),
        CheckConstraint("max_tokens >= 1 and max_tokens <= 131072", name="ck_model_max_tokens"),
        CheckConstraint('context_window_tokens >= 1024 and context_window_tokens <= 1048576', name='ck_model_context_window'),
        CheckConstraint("not is_default or is_enabled", name="ck_model_default_enabled"),
        UniqueConstraint("org_id", "name"),
        UniqueConstraint("org_id", "id"),
        Index("ix_model_configs_org_created", "org_id", "created_at"),
        Index("uq_model_configs_default", "org_id", "model_type", unique=True,
              postgresql_where=text("is_default")),
    )
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    name: Mapped[str] = mapped_column(Text)
    model_type: Mapped[str] = mapped_column(Text, default="chat", server_default="chat")
    provider: Mapped[str] = mapped_column(Text, default="api", server_default="api")
    base_url: Mapped[str] = mapped_column(Text)
    model_name: Mapped[str] = mapped_column(Text)
    temperature: Mapped[float] = mapped_column(Float, default=0.3, server_default="0.3")
    max_tokens: Mapped[int] = mapped_column(Integer, default=4096, server_default="4096")
    context_window_tokens: Mapped[int] = mapped_column(Integer, default=32768, server_default='32768')
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class RefreshToken(Identity, Base):
    __tablename__ = "refresh_tokens"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("auth_sessions.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FileAsset(Identity, Base):
    __tablename__ = "files"
    __table_args__ = (UniqueConstraint("org_id", "id"), UniqueConstraint('org_id', 'owner_id', 'id', name='uq_file_owner'),
                     ForeignKeyConstraint(["org_id", "owner_id"], ["memberships.org_id", "memberships.id"]),
                     CheckConstraint("size_bytes >= 0", name="ck_file_size"),
                     CheckConstraint("status in ('pending','ready','failed','deleting','deleted')", name="ck_file_status"),
                     Index("ix_files_owner_created", "org_id", "owner_id", "created_at"),
                     Index('ix_files_custodian', 'org_id', 'custodian_kb_id'),
                     ForeignKeyConstraint(['org_id', 'custodian_kb_id'], ['knowledge_bases.org_id', 'knowledge_bases.id'], name='fk_files_custodian'))
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    owner_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(Text)
    bucket: Mapped[str] = mapped_column(Text)
    object_key: Mapped[str] = mapped_column(Text, unique=True)
    in_file_space: Mapped[bool] = mapped_column(Boolean, server_default='true')
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    content_type: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(Text, default="pending")
    custodian_kb_id: Mapped[UUID | None] = mapped_column()
    knowledge_dependencies: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class Conversation(Identity, Base):
    expert_release_id: Mapped[UUID | None] = mapped_column()
    project_workspace_id: Mapped[UUID | None] = mapped_column()
    workspace_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    create_request_id: Mapped[UUID | None] = mapped_column()
    create_request_digest: Mapped[str | None] = mapped_column(Text)
    permission_mode: Mapped[str] = mapped_column(Text, default='default', server_default='default')
    permission_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("org_id", "id"), UniqueConstraint('org_id', 'owner_id', 'id', name='uq_conversation_owner'),
                     ForeignKeyConstraint(['org_id', 'owner_id', 'project_workspace_id'],
                         ['project_workspaces.org_id', 'project_workspaces.owner_id', 'project_workspaces.id'],
                         name='fk_conversation_project_workspace'),
                     UniqueConstraint('org_id', 'owner_id', 'create_request_id', name='uq_conversation_create_request'),
                     Index('ix_conversation_project_workspace', 'org_id', 'owner_id', 'project_workspace_id', 'updated_at', 'id'),
                     ForeignKeyConstraint(["org_id", "owner_id"], ["memberships.org_id", "memberships.id"]),
                     ForeignKeyConstraint(["org_id", "model_config_id"], ["model_configs.org_id", "model_configs.id"], name="fk_conversations_model"),
                     ForeignKeyConstraint(['org_id', 'agent_key'], ['agents.org_id', 'agents.key'], name='fk_conversation_agent'),
                     ForeignKeyConstraint(['org_id', 'expert_release_id'], ['expert_releases.org_id', 'expert_releases.id'], name='fk_conversation_expert_release'),
                     CheckConstraint('expert_release_id is null or agent_key is not null', name='ck_conversation_expert_release'),
                     ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id'], name='fk_conversation_skill'),
                     ForeignKeyConstraint(['org_id', 'skill_id', 'skill_release_id'],
                        ['skill_releases.org_id', 'skill_releases.skill_id', 'skill_releases.id'], name='fk_conversation_skill_release'),
                     CheckConstraint('skill_release_id IS NULL OR skill_id IS NOT NULL', name='ck_conversation_skill_release'),
                     CheckConstraint('agent_key is null or skill_id is null', name='ck_conversation_execution_mode'),
                     CheckConstraint("chat_mode in ('ask', 'plan')", name='ck_conversation_chat_mode'),
                     CheckConstraint("agent_key is null or chat_mode = 'ask'", name='ck_conversation_agent_chat_mode'),
                     Index('ix_conversations_skill', 'org_id', 'skill_id', postgresql_where=text('skill_id is not null')),
                     Index('ix_conversations_agent', 'org_id', 'agent_key'),
                     Index("ix_conversations_model", "org_id", "model_config_id"),
                     Index("ix_conversations_owner_updated", "org_id", "owner_id", "updated_at"))
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    owner_id: Mapped[UUID] = mapped_column()
    title: Mapped[str] = mapped_column(Text, default="新会话")
    model_config_id: Mapped[UUID | None] = mapped_column()
    agent_key: Mapped[str | None] = mapped_column(Text)
    skill_id: Mapped[UUID | None] = mapped_column()
    skill_release_id: Mapped[UUID | None] = mapped_column()
    chat_mode: Mapped[str] = mapped_column(Text, default='ask', server_default='ask')
    knowledge_base_ids: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Identity, Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("org_id", "id"), UniqueConstraint('org_id', 'conversation_id', 'id', name='uq_message_conversation'),
                     ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
                     ForeignKeyConstraint(["org_id", "reply_to_id"], ["messages.org_id", "messages.id"], name="fk_message_reply"),
                     CheckConstraint("role in ('user','assistant','system','tool')", name="ck_message_role"),
                     CheckConstraint("status in ('complete','streaming','cancelled','failed')", name="ck_message_status"),
                     ForeignKeyConstraint(['org_id', 'feedback_by_id'], ['memberships.org_id', 'memberships.id'], name='fk_message_feedback_member'),
                     CheckConstraint("feedback IS NULL OR feedback IN ('like','dislike')", name='ck_message_feedback'),
                     CheckConstraint("(feedback IS NULL AND feedback_by_id IS NULL AND feedback_updated_at IS NULL) OR "
                                     "(role = 'assistant' AND feedback_by_id IS NOT NULL AND feedback_updated_at IS NOT NULL)", name='ck_message_feedback_metadata'),
                     Index('ix_messages_feedback_member', 'org_id', 'feedback_by_id', postgresql_where=text('feedback_by_id IS NOT NULL')),
                     Index('ix_messages_feedback_summary', 'org_id', 'conversation_id', 'feedback', postgresql_where=text('feedback IS NOT NULL')),
                     Index("ix_messages_reply", "org_id", "reply_to_id"),
                     Index("uq_messages_client_request", "org_id", "conversation_id", "client_request_id", unique=True,
                           postgresql_where=text("client_request_id is not null")),
                     Index("ix_messages_conversation_created", "org_id", "conversation_id", "created_at"))
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    conversation_id: Mapped[UUID] = mapped_column()
    role: Mapped[str] = mapped_column(Text, default="user")
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="complete", server_default="complete")
    reply_to_id: Mapped[UUID | None] = mapped_column()
    client_request_id: Mapped[UUID | None] = mapped_column()
    run_details: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    feedback: Mapped[str | None] = mapped_column(String(7))
    feedback_by_id: Mapped[UUID | None] = mapped_column()
    feedback_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MessageAttachment(Base):
    __tablename__ = "message_attachments"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "message_id"], ["messages.org_id", "messages.id"]),
        ForeignKeyConstraint(["org_id", "file_id"], ["files.org_id", "files.id"]),
        CheckConstraint("position >= 0 and position < 10", name="ck_message_attachment_position"),
        Index("ix_message_attachments_file", "org_id", "file_id"),
    )
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    file_id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(Integer)


class AuditLog(Identity, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_org_created", "org_id", "created_at"),)
    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(Text)
    resource_type: Mapped[str] = mapped_column(Text)
    resource_id: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    request_id: Mapped[str] = mapped_column(Text)


class LoginLog(Identity, Base):
    __tablename__ = "login_logs"
    __table_args__ = (Index("ix_login_org_created", "org_id", "created_at"),
                     Index("ix_login_limit", "ip", "username", "created_at"))
    org_id: Mapped[UUID | None] = mapped_column(ForeignKey("organizations.id"))
    username: Mapped[str] = mapped_column(Text)
    ip: Mapped[str] = mapped_column(Text)
    success: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(Text)


class RequestLog(Identity, Base):
    __tablename__ = "request_logs"
    __table_args__ = (Index("ix_request_org_created", "org_id", "created_at"),)
    org_id: Mapped[UUID | None] = mapped_column(ForeignKey("organizations.id"))
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    method: Mapped[str] = mapped_column(Text)
    route: Mapped[str] = mapped_column(Text)
    status_code: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(Text, index=True)
