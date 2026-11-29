"""版本化业务技能：指令、输入输出 schema 和工具引用；不执行上传的脚本。"""
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.base import ExecutionScope, ExtensionInput


class SkillDefinition(BaseModel):
    id: UUID
    key: str
    stage: str
    is_visible: bool
    is_enabled: bool
    version: int = Field(ge=1)
    name: str
    description: str
    instructions: str
    input_schema: dict
    output_schema: dict
    tool_names: list[str] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    chat_available: bool = False
    chat_unavailable_reason: str | None = None


class SkillInvocation(ExtensionInput):
    version: int = Field(ge=1)
    client_request_id: UUID
    arguments: dict = Field(default_factory=dict)


class SkillResult(BaseModel):
    invocation_id: UUID
    output: dict


class SkillService(Protocol):
    # 声明当前作用域可用技能的查询契约，结果不应越过组织或权限边界。
    async def list_available(self, scope: ExecutionScope) -> list[SkillDefinition]: ...

    # 声明技能独立调用契约，实现应明确验证输入、权限和实际执行能力。
    async def invoke(self, scope: ExecutionScope, skill_id: UUID, body: SkillInvocation) -> SkillResult:
        """校验组织授权、固定版本、参数 schema 和工具白名单后执行。"""
        ...
