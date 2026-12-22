"""校验 Agent、Skill 定义及修订请求的管理字段，供目录管理接口使用。

组织范围、作者和内置标记均由服务端决定。
"""
import json
from typing import Annotated, Literal
from uuid import UUID
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, create_model, model_validator
from app.modules.base import ExtensionInput
from app.modules.skills.contracts_runtime import SkillRuntime
from app.modules.skills.discovery import DiscoveryConfig
from app.modules.workbuddy.packages import MAX_TEXT_BYTES

Label = Annotated[str, Field(min_length=1, max_length=120)]


def _check_size(value):
    # 智能体正文沿用归档的 UTF-8 字节上限，元数据和独立 Skill 保留原有约束。
    excluded = {'instructions'} if 'executor_key' in type(value).model_fields else set()
    if '\\u0000' in value.model_dump_json() or len(value.model_dump_json(exclude=excluded)) > 100000:
        raise ValueError('定义文本包含非法字符或过长')


def _agent_instructions(value: str) -> str:
    if len(value.encode()) > MAX_TEXT_BYTES:
        raise ValueError('指令超过 256 KiB')
    return value


class SkillReleasePreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)


class SkillReleasePublish(SkillReleasePreview):
    expected_active_release_id: UUID | None
    expected_digest: str = Field(pattern=r'^[0-9a-f]{64}$')
    client_request_id: UUID


class DefinitionIn(ExtensionInput):
    key: str = Field(pattern=r'^[a-z][a-z0-9_-]{1,63}$')
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default='', max_length=2000)
    instructions: str = Field(default='', max_length=12000)
    is_visible: bool = True
    is_enabled: bool = False

    # 约束定义元数据的大小和字段集合，避免管理输入绕过结构边界。
    @model_validator(mode='after')
    def bounded(self):
        json.dumps(self.model_dump(mode='json'), allow_nan=False)
        _check_size(self)
        return self


class AgentIn(DefinitionIn):
    instructions: Annotated[str, Field(max_length=MAX_TEXT_BYTES), AfterValidator(_agent_instructions)] = ''
    executor_key: Literal['manuscript', 'academic_proposal', 'academic_review', 'academic_paper', 'academic_grant', 'academic_revision', 'workbuddy'] = 'manuscript'
    executor_version: Literal[1] = 1
    subtitle: str = Field(default='', max_length=200)
    category: str = Field(default='内容创作', min_length=1, max_length=64)
    icon: Literal['file-pen', 'bot', 'book', 'flask', 'chart', 'lightbulb', 'users'] = 'file-pen'
    tags: list[Label] = Field(default_factory=list, max_length=12)
    abilities: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(default_factory=list, max_length=12)
    examples: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(default_factory=list, max_length=12)
    skill_ids: list[UUID] = Field(default_factory=list, max_length=20)


class SkillIn(DefinitionIn):
    uses_releases: bool = False
    runtime_config: SkillRuntime | None = None
    discovery_config: DiscoveryConfig | None = None
    stage: Literal['planning', 'drafting', 'reviewing', 'custom'] = 'custom'
    input_schema: dict[str, JsonValue] = Field(default_factory=dict)
    output_schema: dict[str, JsonValue] = Field(default_factory=dict)
    tool_names: list[Label] = Field(default_factory=list, max_length=20)
    required_permissions: list[Label] = Field(default_factory=list, max_length=30)


class RevisionPatch(ExtensionInput):
    expected_version: int = Field(ge=1)

    # 验证更新字段确有可保存内容，并保留预期版本用于并发覆盖检查。
    @model_validator(mode='after')
    def changed(self):
        json.dumps(self.model_dump(mode='json', exclude_unset=True), allow_nan=False)
        if not self.model_fields_set - {'expected_version'}:
            raise ValueError('请至少修改一个字段')
        _check_size(self)
        return self


# 未提供的字段省略默认值；显式传入 null 时仍按原非空类型校验。
AgentPatch = create_model('AgentPatch', __base__=RevisionPatch, **{key: (field.rebuild_annotation(), None) for key, field in AgentIn.model_fields.items()})
SkillPatch = create_model('SkillPatch', __base__=RevisionPatch, **{key: (field.rebuild_annotation(), None)
    for key, field in SkillIn.model_fields.items() if key != 'uses_releases'})
