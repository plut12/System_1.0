"""初期兼容协议；新业务从 rag/skills/agents 各自契约扩展，非现有聊天 SSE 格式。"""
from collections.abc import AsyncIterator
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field


class RunEvent(BaseModel):
    run_id: UUID
    sequence: int = Field(ge=0)
    type: Literal["started", "delta", "citation", "tool_started", "tool_finished", "completed", "failed"]
    data: dict


class RetrievalHit(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_version: int
    text: str
    score: float


class ModelGateway(Protocol):
    # 声明模型增量输出契约，具体提供方负责协议转换和资源清理。
    def stream(self, run_id: UUID, messages: list[dict]) -> AsyncIterator[RunEvent]: ...
    # 声明取消模型运行的契约，作用于指定请求而非整个组织服务。
    async def cancel(self, run_id: UUID) -> None: ...


class Retriever(Protocol):
    # 声明带执行作用域的检索接口，实现必须复核知识库访问权限。
    async def retrieve(self, org_id: UUID, member_id: UUID, authorized_kb_ids: list[UUID],
                       query: str, limit: int = 10) -> list[RetrievalHit]: ...


class AgentRunner(Protocol):
    # 声明 Agent 过程事件的流式接口，区分任务事实与前端连接状态。
    def stream(self, org_id: UUID, member_id: UUID, agent_version_id: UUID,
               run_id: UUID, prompt: str) -> AsyncIterator[RunEvent]: ...
    # 声明 Agent 的运行取消接口，具体实现负责停止和持久终态。
    async def cancel(self, org_id: UUID, member_id: UUID, run_id: UUID) -> None: ...
