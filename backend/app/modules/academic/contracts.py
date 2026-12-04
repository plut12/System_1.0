"""定义学术项目及其写作节点的数据结构，分别校验用户输入与节点输出。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.modules.base import ExtensionInput
from app.modules.agents.manuscript.contracts import Block, Node

Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]


class AcademicInput(ExtensionInput):
    # 校验请求序列化后的整体大小等输入约束，避免多个合法字段组合出过大的载荷。
    @model_validator(mode="after")
    def safe_payload(self):
        encoded = self.model_dump_json()
        if len(encoded) > 300000 or "\\u0000" in encoded:
            raise ValueError("输入内容过长或含非法字符")
        return self


class ProjectIn(AcademicInput):
    template_version_id: UUID
    conversation_id: UUID | None = None
    agent_key: Key | None = None
    title: str = Field(min_length=1, max_length=200)
    fields: dict[str, str] = Field(default_factory=dict, max_length=30)
    target_length: int = Field(default=6000, ge=1000, le=18000)

    # 按序列化大小限制该结构的整体载荷，超过上限即返回校验错误。
    @model_validator(mode="after")
    def bounded(self):
        if len(self.model_dump_json()) > 80000 or "\\u0000" in self.model_dump_json():
            raise ValueError("输入内容过长或含非法字符")
        return self


class ProjectPatch(AcademicInput):
    expected_revision: int = Field(ge=1)
    fields: dict[str, str] | None = Field(default=None, max_length=30)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    target_length: int | None = Field(default=None, ge=1000, le=18000)


class AttachmentBatch(AcademicInput):
    expected_revision: int = Field(ge=1)
    attachment_ids: list[UUID] = Field(min_length=1, max_length=30)


class SourceIn(AcademicInput):
    expected_revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=500)
    authors: str = Field(default="", max_length=1000)
    year: str = Field(default="", max_length=10)
    doi: str = Field(default="", max_length=250)
    evidence_level: Literal["abstract", "fulltext", "user_provided"] = "user_provided"
    text: str = Field(default="", max_length=100000)
    file_id: UUID | None = None
    knowledge_document_id: UUID | None = None

    # 检查所选来源类型与文本、文件或知识文档字段一致，拒绝多来源同时绑定。
    @model_validator(mode="after")
    def one_source(self):
        if (
            sum(
                [
                    bool(self.text.strip()),
                    self.file_id is not None,
                    self.knowledge_document_id is not None,
                ]
            )
            != 1
        ):
            raise ValueError("请选择一种资料来源")
        if "\\u0000" in self.model_dump_json():
            raise ValueError("资料含非法字符")
        return self


class SourcePatch(AcademicInput):
    expected_revision: int = Field(ge=1)
    included: bool
    exclusion_reason: str = Field(default="", max_length=1000)


class RunIn(AcademicInput):
    expected_workspace_revision: int | None = Field(default=None, ge=0, strict=True)
    expected_permission_revision: int | None = Field(default=None, ge=0, strict=True)
    expected_revision: int = Field(ge=1)
    client_request_id: UUID
    model_config_id: UUID
    command: Literal["prepare", "compose", "review", "rewrite", "export"]
    section_id: Key | None = None
    instructions: str = Field(default="", max_length=6000)
    message: str = Field(default="", max_length=6000)


class OutlineSection(Node):
    id: Key
    heading: str = Field(min_length=1, max_length=160)
    purpose: str = Field(default="", max_length=1000)


class AcademicOutline(Node):
    sections: list[OutlineSection] = Field(min_length=1, max_length=12)
    gaps: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=20
    )


class OutlineIn(AcademicInput):
    expected_revision: int = Field(ge=1)
    outline: AcademicOutline
    confirmed: bool = True


class AcademicSection(Node):
    id: Key
    heading: str = Field(min_length=1, max_length=160)
    blocks: list[Block] = Field(min_length=1, max_length=30)
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=60)
    locked: bool = False


class SectionIn(AcademicInput):
    expected_revision: int = Field(ge=1)
    document_revision: int = Field(ge=1)
    section: AcademicSection


class AcceptanceIn(AcademicInput):
    expected_revision: int = Field(ge=1)
    document_revision: int = Field(ge=1)


class ExtractedEvidence(Node):
    passage_id: str = Field(min_length=1, max_length=80)
    quote: str = Field(min_length=8, max_length=2000)
    finding: str = Field(min_length=1, max_length=2000)
    method: str = Field(default="", max_length=1000)
    limitation: str = Field(default="", max_length=1000)
    theme: str = Field(default="", max_length=300)


class EvidenceResult(Node):
    items: list[ExtractedEvidence] = Field(default_factory=list, max_length=8)
    gaps: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=10
    )


class SynthesisResult(Node):
    themes: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=12
    )
    agreements: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=12
    )
    disagreements: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=12
    )
    gaps: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=12
    )


class ReviewFinding(Node):
    section_id: str = Field(max_length=64)
    severity: Literal["info", "warning", "error"]
    message: str = Field(min_length=1, max_length=2000)
    evidence_id: UUID | None = None


class AcademicReview(Node):
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=60)
    summary: str = Field(min_length=1, max_length=3000)
