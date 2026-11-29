"""Agent 契约；运行状态独立于 messages，不假设 HTTP 连接等于持久任务。"""
from collections.abc import AsyncIterator
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.base import ExecutionScope, ExtensionInput


class AgentRunRequest(ExtensionInput):
    expected_permission_revision: int | None = Field(default=None, ge=0, strict=True)
    agent_version_id: UUID
    client_request_id: UUID
    prompt: str = Field(min_length=1, max_length=20000)
    conversation_id: UUID | None = None
    model_config_id: UUID | None = None


class AgentRunRef(BaseModel):
    run_id: UUID
    status: Literal["queued", "running", "completed", "failed", "cancelled"]


class AgentEvent(BaseModel):
    run_id: UUID
    sequence: int = Field(ge=0)
    type: Literal["started", "status", "delta", "citation", "tool_started", "tool_finished", "heartbeat", "completed", "failed", "cancelled"]
    data: dict = Field(default_factory=dict)


class ToolCall(BaseModel):
    """内部工具调用；权限/参数由服务端运行快照约束，不接受任意脚本路径。"""

    call_id: UUID
    tool_name: str
    arguments: dict
    idempotency_key: str


class ToolExecutor(Protocol):
    # 定义授权工具的异步执行契约；实现必须使用传入作用域验证资源访问。
    async def execute(self, scope: ExecutionScope, call: ToolCall) -> dict: ...


class AgentService(Protocol):
    # 定义持久 Agent 运行的创建契约，返回运行标识和状态而非隐式阻塞等待。
    async def create_run(self, scope: ExecutionScope, body: AgentRunRequest) -> AgentRunRef: ...
    # 定义从指定序号读取运行事件的异步迭代接口，便于断线恢复。
    def events(self, scope: ExecutionScope, run_id: UUID, after_sequence: int = 0) -> AsyncIterator[AgentEvent]: ...
    # 定义按作用域取消运行的接口，取消请求应由持久执行层处理。
    async def cancel(self, scope: ExecutionScope, run_id: UUID) -> AgentRunRef: ...
