"""定义工具目录对外返回的元数据结构，统一描述工具及其可用性。"""
from typing import Literal

from pydantic import BaseModel


class ToolDefinition(BaseModel):
    key: str
    name: str
    description: str
    category: str
    icon: str
    version: str = '1.0'
    output_formats: list[str]
    available: bool
    direct_available: bool = False
    direct_supported: bool = False
    sandbox_allow_projects: bool = False
    sandbox_allow_devices: bool = False
    unavailable_reason: str | None = None
    invocation_mode: Literal['agent', 'planner'] = 'agent'
    agent_key: str = 'manuscript'

