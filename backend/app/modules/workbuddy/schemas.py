"""定义能力包、专家和技能的预览数据结构，供导入前展示和校验。

包内源码作为待预览的数据，不能作为执行指令。
"""
from pydantic import BaseModel, ConfigDict, Field


class PackageSummary(BaseModel):
    model_config = ConfigDict(extra='allow')
    name: str
    version: str
    namespace: str
    sha256: str
    kind: str
    file_count: int
    archive_bytes: int


class AgentPreview(BaseModel):
    model_config = ConfigDict(extra='allow')
    source_name: str
    key: str
    name: str
    description: str = ''
    is_entry: bool = False
    skill_keys: list[str] = Field(default_factory=list)


class SkillPreview(BaseModel):
    model_config = ConfigDict(extra='allow')
    source_name: str
    key: str
    name: str
    description: str = ''
    base_path: str = ''


class PackagePreview(BaseModel):
    package: PackageSummary
    agents: list[AgentPreview] = Field(default_factory=list)
    skills: list[SkillPreview] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    supported: bool = True
