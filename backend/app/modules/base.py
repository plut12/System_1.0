"""扩展模块共享作用域、输入约束及占位状态；不依赖 ORM 或具体 Agent 框架。"""
from dataclasses import dataclass
from typing import Literal, NoReturn
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.core.errors import fail


@dataclass(frozen=True)
class ExecutionScope:
    """仅由服务端认证上下文创建；member_id 是 memberships.id。"""

    org_id: UUID
    member_id: UUID
    user_id: UUID
    request_id: str
    permissions: frozenset[str]
    session_id: UUID | None = None


class ExtensionInput(BaseModel):
    # 拒绝客户端夹带 org_id、owner_id 或所谓的已授权资源集合。
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Capability(BaseModel):
    module: Literal["rag", "skill", "agent"]
    available: bool = False
    status: Literal["reserved", "available"] = "reserved"
    contract_version: str = "v1"


# 统一报告预留模块未接入，不用空结果或伪造成功掩盖能力缺失。
def unavailable(module: Literal["rag", "skill", "agent"]) -> NoReturn:
    labels = {"rag": "知识库检索", "skill": "业务技能", "agent": "智能体编排"}
    fail(501, module.upper() + "_NOT_IMPLEMENTED", labels[module] + "接口已预留，功能尚未实现")
