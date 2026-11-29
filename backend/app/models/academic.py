"""定义学术模板、写作项目、文档版本、证据、节点运行和导出记录的数据库映射。

模板定义按组织共享，项目及其证据按所有者隔离。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.entities import Identity


# 构造包含组织和所有者的项目复合外键，防止关联到其他成员的写作项目。
def project_fk():
    return ForeignKeyConstraint(
        ["org_id", "owner_id", "project_id"],
        ["writing_projects.org_id", "writing_projects.owner_id", "writing_projects.id"],
    )


class AcademicTemplate(Identity, Base):
    __tablename__ = "academic_templates"
    __table_args__ = (
        ForeignKeyConstraint(["org_id"], ["organizations.id"]),
        CheckConstraint(
            "task in ('proposal','review','paper','grant','revision')",
            name="ck_academic_template_task",
        ),
        UniqueConstraint("org_id", "id", name="uq_academic_template_org"),
        UniqueConstraint("org_id", "key", name="uq_academic_template_key"),
    )
    org_id: Mapped[UUID] = mapped_column()
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    task: Mapped[str] = mapped_column(Text)
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )


class AcademicTemplateVersion(Identity, Base):
    __tablename__ = "academic_template_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "template_id"],
            ["academic_templates.org_id", "academic_templates.id"],
        ),
        UniqueConstraint("org_id", "id", name="uq_academic_template_version_org"),
        UniqueConstraint(
            "org_id", "template_id", "version", name="uq_academic_template_version"
        ),
        CheckConstraint("version >= 1", name="ck_academic_template_version"),
    )
    org_id: Mapped[UUID] = mapped_column()
    template_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict] = mapped_column(JSONB)
    sha256: Mapped[str] = mapped_column(Text)


class WritingProject(Identity, Base):
    __tablename__ = "writing_projects"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "owner_id"], ["memberships.org_id", "memberships.id"]
        ),
        ForeignKeyConstraint(
            ["org_id", "template_version_id"],
            ["academic_template_versions.org_id", "academic_template_versions.id"],
        ),
        ForeignKeyConstraint(
            ["org_id", "agent_id"],
            ["agents.org_id", "agents.id"],
            name="fk_writing_project_agent",
        ),
        ForeignKeyConstraint(
            ["org_id", "owner_id", "conversation_id"],
            ["conversations.org_id", "conversations.owner_id", "conversations.id"],
            name="fk_writing_project_conversation",
        ),
        UniqueConstraint(
            "org_id",
            "owner_id",
            "conversation_id",
            name="uq_writing_project_conversation",
        ),
        UniqueConstraint("org_id", "owner_id", "id", name="uq_writing_project_owner"),
        CheckConstraint(
            "revision >= 1 and document_revision >= 0 and outline_revision >= 0",
            name="ck_writing_project_revision",
        ),
        CheckConstraint(
            "target_length between 1000 and 18000", name="ck_writing_project_length"
        ),
        CheckConstraint(
            "state in ('draft','running','awaiting_outline','outline_confirmed','review_required','accepted','ready','failed','cancelled')",
            name="ck_writing_project_state",
        ),
        Index("ix_writing_projects_owner", "org_id", "owner_id", "updated_at"),
        Index("ix_writing_projects_template", "org_id", "template_version_id"),
        Index("ix_writing_projects_agent", "org_id", "agent_id"),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    template_version_id: Mapped[UUID] = mapped_column()
    agent_id: Mapped[UUID | None] = mapped_column()
    conversation_id: Mapped[UUID | None] = mapped_column()
    title: Mapped[str] = mapped_column(Text)
    task: Mapped[str] = mapped_column(Text)
    fields: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    target_length: Mapped[int] = mapped_column(
        Integer, default=6000, server_default="6000"
    )
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    document_revision: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    outline_revision: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    outline_confirmed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    outline: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    synthesis: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    state: Mapped[str] = mapped_column(Text, default="draft", server_default="draft")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=func.now(), server_default=func.now()
    )


class WritingDocumentVersion(Identity, Base):
    __tablename__ = "writing_document_versions"
    __table_args__ = (
        project_fk(),
        UniqueConstraint("org_id", "owner_id", "id", name="uq_writing_document_owner"),
        UniqueConstraint(
            "org_id",
            "owner_id",
            "project_id",
            "revision",
            name="uq_writing_document_revision",
        ),
        CheckConstraint("revision >= 1", name="ck_writing_document_revision"),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_id: Mapped[UUID] = mapped_column()
    revision: Mapped[int] = mapped_column(Integer)
    document: Mapped[dict] = mapped_column(JSONB)
    change_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    review: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WritingSource(Identity, Base):
    __tablename__ = "writing_project_sources"
    __table_args__ = (
        project_fk(),
        UniqueConstraint(
            "org_id", "owner_id", "project_id", "id", name="uq_writing_source_project"
        ),
        UniqueConstraint(
            "org_id",
            "owner_id",
            "project_id",
            "identity_key",
            name="uq_writing_source_identity",
        ),
        CheckConstraint(
            "evidence_level in ('abstract','fulltext','user_provided')",
            name="ck_writing_source_level",
        ),
        ForeignKeyConstraint(["org_id", "file_id"], ["files.org_id", "files.id"]),
        ForeignKeyConstraint(
            ["org_id", "knowledge_base_id", "knowledge_document_id"],
            [
                "knowledge_documents.org_id",
                "knowledge_documents.knowledge_base_id",
                "knowledge_documents.id",
            ],
        ),
        Index("ix_writing_source_project", "org_id", "owner_id", "project_id"),
        Index("ix_writing_source_file", "org_id", "file_id"),
        Index(
            "ix_writing_source_knowledge",
            "org_id",
            "knowledge_base_id",
            "knowledge_document_id",
        ),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_id: Mapped[UUID] = mapped_column()
    identity_key: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    authors: Mapped[str] = mapped_column(Text, default="", server_default="")
    year: Mapped[str] = mapped_column(Text, default="", server_default="")
    doi: Mapped[str] = mapped_column(Text, default="", server_default="")
    evidence_level: Mapped[str] = mapped_column(Text)
    metadata_status: Mapped[str] = mapped_column(
        Text,
        default="user_provided_unverified",
        server_default="user_provided_unverified",
    )
    included: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    exclusion_reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    file_id: Mapped[UUID | None] = mapped_column()
    file_sha256: Mapped[str | None] = mapped_column(Text)
    knowledge_base_id: Mapped[UUID | None] = mapped_column()
    knowledge_document_id: Mapped[UUID | None] = mapped_column()
    document_version: Mapped[int | None] = mapped_column(Integer)
    passages: Mapped[list] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )


class WritingEvidence(Identity, Base):
    __tablename__ = "writing_evidence"
    __table_args__ = (
        project_fk(),
        ForeignKeyConstraint(
            ["org_id", "owner_id", "project_id", "source_id"],
            [
                "writing_project_sources.org_id",
                "writing_project_sources.owner_id",
                "writing_project_sources.project_id",
                "writing_project_sources.id",
            ],
        ),
        Index(
            "ix_writing_evidence_source",
            "org_id",
            "owner_id",
            "project_id",
            "source_id",
        ),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_id: Mapped[UUID] = mapped_column()
    source_id: Mapped[UUID] = mapped_column()
    input_digest: Mapped[str] = mapped_column(Text)
    content: Mapped[dict] = mapped_column(JSONB)


class WritingNodeRun(Identity, Base):
    __tablename__ = "writing_node_runs"
    __table_args__ = (
        project_fk(),
        ForeignKeyConstraint(
            ["org_id", "owner_id", "run_id"],
            ["agent_runs.org_id", "agent_runs.owner_id", "agent_runs.id"],
        ),
        UniqueConstraint(
            "org_id", "owner_id", "run_id", "node_key", name="uq_writing_node_key"
        ),
        Index("ix_writing_nodes_project", "org_id", "owner_id", "project_id"),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    node_key: Mapped[str] = mapped_column(Text)
    input_digest: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        Text, default="completed", server_default="completed"
    )
    output: Mapped[dict] = mapped_column(JSONB)
    metrics: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    lease_token: Mapped[UUID] = mapped_column()


class WritingExport(Identity, Base):
    __tablename__ = "writing_exports"
    __table_args__ = (
        project_fk(),
        ForeignKeyConstraint(
            ["org_id", "owner_id", "document_id"],
            [
                "writing_document_versions.org_id",
                "writing_document_versions.owner_id",
                "writing_document_versions.id",
            ],
        ),
        ForeignKeyConstraint(
            ["org_id", "owner_id", "file_id"],
            ["files.org_id", "files.owner_id", "files.id"],
        ),
        UniqueConstraint(
            "org_id",
            "owner_id",
            "document_id",
            "format",
            name="uq_writing_export_format",
        ),
        Index("ix_writing_exports_project", "org_id", "owner_id", "project_id"),
        Index("ix_writing_exports_file", "org_id", "owner_id", "file_id"),
    )
    org_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    project_id: Mapped[UUID] = mapped_column()
    document_id: Mapped[UUID] = mapped_column()
    file_id: Mapped[UUID] = mapped_column()
    format: Mapped[str] = mapped_column(Text)
