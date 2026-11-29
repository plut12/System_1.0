"""知识库业务类型；请求中的知识库 ID 是申请范围，服务端必须重新授权。"""
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.base import ExecutionScope, ExtensionInput
from app.modules.contracts import RetrievalHit
from app.core.validation import DatabaseText


class KnowledgeBaseIn(ExtensionInput):
    name: DatabaseText = Field(min_length=1, max_length=100)
    description: DatabaseText = Field(default='', max_length=2000)
    visibility: Literal['private', 'restricted', 'organization'] = 'private'
    embedding_model_id: UUID
    rerank_model_id: UUID | None = None
    chunk_size: int = Field(default=900, ge=256, le=3000)
    chunk_overlap: int = Field(default=120, ge=0, le=1000)

    # 校验分块长度和重叠等参数之间的约束，避免入库时无法形成有效滑动窗口。
    @model_validator(mode='after')
    def valid_chunks(self):
        if self.chunk_overlap >= self.chunk_size / 2:
            raise ValueError('重叠长度应小于片段长度的一半')
        return self


class KnowledgeBaseUpdate(KnowledgeBaseIn):
    expected_revision: int = Field(ge=1)


class RetrievalRequest(ExtensionInput):
    query: DatabaseText = Field(min_length=1, max_length=20000)
    knowledge_base_ids: list[UUID] = Field(min_length=1, max_length=100)
    limit: int = Field(default=10, ge=1, le=50)

    # 拒绝检索范围内重复的知识库标识，保持授权与召回集合明确。
    @field_validator('knowledge_base_ids')
    @classmethod
    def unique_scope(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('知识库不能重复')
        return value


class Citation(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_version: int = Field(ge=1)
    locator: str | None = None  # 页码/段落位置；不是未经鉴权的文件 URL。
    n: int = 0
    knowledge_base_id: UUID | None = None
    file_id: UUID | None = None
    filename: str = ''
    can_download: bool = False
    chapter_path: str = ''
    page: int | None = None
    text: str = ''
    score: float = 0
    channels: list[str] = Field(default_factory=list)


class RetrievalResult(BaseModel):
    hits: list[RetrievalHit]
    citations: list[Citation]
    retrieval_id: UUID
    diagnostics: dict = Field(default_factory=dict)


class IndexRequest(ExtensionInput):
    knowledge_base_id: UUID
    file_ids: list[UUID] = Field(min_length=1, max_length=100)
    client_request_id: UUID
    initial_restricted: bool = False

    # 拒绝入库请求中重复出现的文件标识，避免重复提交原件。
    @field_validator('file_ids')
    @classmethod
    def unique_files(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('文件不能重复')
        return value


class IndexJobRef(BaseModel):
    job_id: UUID
    status: str
    job_ids: list[UUID] = Field(default_factory=list)
    document_ids: list[UUID] = Field(default_factory=list)
    queued_count: int = 0
    reused_count: int = 0


class RagService(Protocol):
    # 声明检索服务契约，输入含授权作用域，输出为可追溯的检索结果。
    async def retrieve(self, scope: ExecutionScope, body: RetrievalRequest) -> RetrievalResult:
        """先查 PostgreSQL ACL，向量召回后复核文档版本/可见状态。"""
        ...

    # 声明持久索引任务的提交契约，不要求在 HTTP 请求中同步处理文档。
    async def enqueue_index(self, scope: ExecutionScope, body: IndexRequest) -> IndexJobRef:
        """持久化任务后返回，不在 HTTP 事务中执行解析和 Embedding。"""
        ...
