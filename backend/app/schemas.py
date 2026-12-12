# 定义登录、模型配置、成员角色、会话等 API 请求的数据结构和输入限制。
from uuid import UUID

from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.core.model_urls import normalize_model_base_url
from app.core.context_budget import available_input_tokens, MIN_INPUT_TOKENS
from app.core.validation import DatabaseText
from app.modules.agents.turn_capabilities import TurnSelection


class PromptEnhanceIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model_config_id: UUID
    content: str = Field(min_length=1, max_length=20000)
    max_length: Literal[6000, 20000] = 20000
    chat_mode: Literal['ask', 'plan'] = 'ask'

    # 拒绝空白和 NUL 草稿；保留原始空白，便于前端精确恢复用户输入。
    @field_validator('content')
    @classmethod
    def valid_draft(cls, value):
        if not value.strip() or '\x00' in value:
            raise ValueError('请输入有效的待增强内容')
        return value


class LoginIn(BaseModel):
    username: DatabaseText = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    org_slug: DatabaseText = "haigong"


class ChangePasswordIn(BaseModel):
    current_password: SecretStr = Field(min_length=1, max_length=128)
    new_password: SecretStr = Field(min_length=12, max_length=128)


class ModelConfigIn(BaseModel):
    name: DatabaseText = Field(min_length=1, max_length=64)
    model_type: Literal["chat", "embedding", "rerank"] = "chat"
    provider: Literal["ollama", "api"] = "api"
    base_url: str = Field(min_length=1, max_length=2048)
    model_name: DatabaseText = Field(min_length=1, max_length=128)
    temperature: float = Field(default=0.3, ge=0, le=2, allow_inf_nan=False)
    max_tokens: int = Field(default=4096, ge=1, le=131072)
    context_window_tokens: int = Field(default=32768, ge=1024, le=1048576)
    api_key: SecretStr | None = Field(default=None, max_length=8192)
    clear_api_key: bool = False
    is_enabled: bool = True
    is_default: bool = False

    # 去除模型显示名称首尾空白并拒绝空名称，保持目录与唯一性含义一致。
    @field_validator("name", "model_name")
    @classmethod
    def meaningful_name(cls, value):
        if not value.strip():
            raise ValueError("名称不能为空")
        return value.strip()

    # 验证模型根地址协议和结构，拒绝内嵌凭据、查询串及片段。
    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value):
        value = value.strip()
        if any(ord(c) <= 32 or ord(c) == 127 for c in value) or "\\" in value:
            raise ValueError("服务地址无效")
        try:
            parsed = urlsplit(value)
            _ = parsed.port  # 触发端口格式及范围校验。
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
                raise ValueError("服务地址无效")
        except ValueError:
            raise ValueError("请填写不含凭据、查询参数和片段的 HTTP(S) 服务地址") from None
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))

    # 检查模型用途、提供方式和参数组合，避免保存无法合法调用的配置。
    @model_validator(mode="after")
    def valid_settings(self):
        if self.model_type == 'chat' and available_input_tokens(self.context_window_tokens, self.max_tokens) < MIN_INPUT_TOKENS:
            raise ValueError('最大输出必须比上下文容量至少小 1280 token（1024 安全余量 + 256 最小输入）；知识库问答还需为检索片段预留空间')
        # 接受服务根地址或截图中常见的完整接口地址，统一保存为服务根地址。
        self.base_url = normalize_model_base_url(self.base_url, self.provider)
        if self.is_default and not self.is_enabled:
            raise ValueError("停用的模型不能设为默认")
        if self.clear_api_key and self.api_key and self.api_key.get_secret_value().strip():
            raise ValueError("清除密钥时不能同时填写新密钥")
        return self


class UserCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(pattern=r"^[a-z][a-z0-9_.-]{2,63}$")
    display_name: DatabaseText = Field(min_length=1, max_length=64)
    password: str = Field(min_length=12, max_length=128)
    role_ids: list[UUID] = Field(min_length=1, max_length=20)
    expected_role_revisions: dict[UUID, int]

    # 去除名称两端空白并拒绝空名称，使成员管理输入具有可显示的值。
    @field_validator('display_name', mode='before')
    @classmethod
    def meaningful_name(cls, value):
        if not isinstance(value, str):
            return value
        if not value.strip():
            raise ValueError('显示姓名不能为空')
        return value.strip()


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    display_name: DatabaseText | None = Field(min_length=1, max_length=64)
    is_active: bool
    role_ids: list[UUID] = Field(min_length=1, max_length=20)
    expected_authz_version: int = Field(ge=1)
    expected_role_revisions: dict[UUID, int]

    # 更新请求允许省略名称；显式提供名称时修剪空白并拒绝空值。
    @field_validator('display_name', mode='before')
    @classmethod
    def meaningful_name(cls, value):
        if not isinstance(value, str):
            return value
        if value is not None and not value.strip():
            raise ValueError('显示姓名不能为空；使用 null 清除组织别名')
        return value.strip() if value is not None else None


class RoleIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,63}$")
    name: DatabaseText = Field(min_length=1, max_length=64)
    permissions: list[str] = Field(max_length=100)

    # 在进入业务层前规范化名称字段，避免只含空白的名称入库。
    @field_validator('name', mode='before')
    @classmethod
    def meaningful_name(cls, value):
        if not isinstance(value, str):
            return value
        if not value.strip():
            raise ValueError('名称不能为空')
        return value.strip()


class RoleUpdate(RoleIn):
    expected_revision: int = Field(ge=1)


class ConversationIn(BaseModel):
    title: DatabaseText = Field(default="新会话", min_length=1, max_length=120)

    # 规范化会话标题并拒绝纯空白输入，保留可读的历史名称。
    @field_validator("title")
    @classmethod
    def meaningful_title(cls, value):
        if not value.strip():
            raise ValueError("标题不能为空")
        return value.strip()


class ConversationCreate(ConversationIn):
    project_workspace_id: UUID | None = None
    client_request_id: UUID | None = None
    permission_mode: Literal['default', 'full_access'] = 'default'
    acknowledged: bool = Field(default=False, strict=True)
    model_config_id: UUID | None = None
    agent_key: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_-]{1,63}$')
    expected_expert_release_id: UUID | None = None
    skill_id: UUID | None = None
    skill_release_id: UUID | None = None
    skill_version: int | None = Field(default=None, ge=1)
    chat_mode: Literal['ask', 'plan'] = 'ask'
    knowledge_base_ids: list[UUID] = Field(default_factory=list, max_length=20)

    # 验证专家与独立技能绑定互斥，专家会话不能使用普通 Plan 模式。
    @model_validator(mode='after')
    def execution_mode(self):
        if self.expected_expert_release_id and not self.agent_key:
            raise ValueError('请为发布版本指定专家')
        if self.agent_key and self.skill_id:
            raise ValueError('请选择 Agent 或 Skill 中的一种执行方式')
        if (self.skill_release_id or self.skill_version) and not self.skill_id:
            raise ValueError('请为发布版本指定技能')
        if self.agent_key and self.chat_mode != 'ask':
            raise ValueError('专家会话使用其自己的执行流程，不能选择普通问答的规划模式')
        if self.knowledge_base_ids and (self.agent_key or self.chat_mode != 'ask'):
            raise ValueError('知识库问答请使用普通 Ask 模式')
        if len(self.knowledge_base_ids) != len(set(self.knowledge_base_ids)):
            raise ValueError('知识库不能重复')
        return self


class ConversationKnowledgeIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    knowledge_base_ids: list[UUID] = Field(max_length=20)

    # 校验所选知识库标识唯一，避免解释会话检索范围时出现重复项。
    @field_validator('knowledge_base_ids')
    @classmethod
    def unique_bases(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('知识库不能重复')
        return value


class ConversationModeIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    chat_mode: Literal['ask', 'plan']


class ConversationSkillIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    skill_id: UUID | None
    skill_version: int | None = Field(default=None, ge=1)
    skill_release_id: UUID | None = None

    @model_validator(mode='after')
    def check_release(self):
        if self.skill_release_id and not self.skill_id:
            raise ValueError('请为发布版本指定技能')
        return self


class ConversationModelIn(BaseModel):
    model_config_id: UUID | None


class MessageFeedbackIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    feedback: Literal['like', 'dislike'] | None


class MessageIn(BaseModel):
    expected_workspace_revision: int | None = Field(default=None, ge=0, strict=True)
    client_request_id: UUID | None = None
    content: DatabaseText = Field(default="", max_length=20000)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=10)

    # 清除输入首尾空白，附件消息是否允许空正文由组合校验决定。
    @field_validator("content")
    @classmethod
    def meaningful_content(cls, value):
        return value.strip()

    # 要求文字或附件至少一项存在，并拒绝同一输入重复关联附件。
    @model_validator(mode="after")
    def valid_message(self):
        if not self.content and not self.attachment_ids:
            raise ValueError("请输入内容或添加附件")
        if len(set(self.attachment_ids)) != len(self.attachment_ids):
            raise ValueError("不能重复添加同一附件")
        return self


class ChatRunIn(BaseModel):
    expected_workspace_revision: int | None = Field(default=None, ge=0, strict=True)
    attachment_entry_ids: dict[UUID, UUID] | None = Field(default=None, max_length=10)
    selection: TurnSelection | None = None
    expected_permission_revision: int | None = Field(default=None, ge=0, strict=True)
    model_config = ConfigDict(extra='forbid')
    client_request_id: UUID
    content: DatabaseText = Field(default="", max_length=20000)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=10)
    user_message_id: UUID | None = None
    retry_from_assistant_message_id: UUID | None = None
    skill_id: UUID | None = None
    skill_release_id: UUID | None = None
    skill_version: int | None = Field(default=None, ge=1)
    chat_mode: Literal['ask', 'plan'] | None = None

    # 区分新提问与重新生成，禁止重试请求同时提交新正文或附件。
    @model_validator(mode="after")
    def valid_run(self):
        self.content = self.content.strip()
        if self.retry_from_assistant_message_id and (not self.user_message_id or self.selection):
            raise ValueError("按原版本重试需要指定原问题和答复")
        if self.attachment_entry_ids and set(self.attachment_entry_ids).difference(self.attachment_ids):
            raise ValueError("目录项必须对应本次显式选择的附件")
        if self.user_message_id:
            if self.content or self.attachment_ids:
                raise ValueError("重新生成不能同时提交新内容")
        elif not self.content:
            raise ValueError("请输入问题")
        return self
