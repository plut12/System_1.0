"""模型动作与人工恢复的受限契约，不接收可执行代码或任意函数名。"""
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator
from pydantic_core import PydanticCustomError
from app.modules.agents.turn_capabilities import TurnSelection

INITIAL_ROUND_LIMIT = 32
MAX_ROUND_LIMIT = 96

REFLECTION_PROTOCOL = (
    '反思是控制动作 action="reflect"，不是 tool 名称，也不是 final。'
    '短文本完整正文放入 arguments.candidate（非空字符串，最多30000字符）；'
    '长文使用 arguments.candidate_file_id 指向本任务已发布的完整Markdown文件，二者只能提供一项，'
    '不要把反思结论、passed 或思维过程当作候选正文。精确示例：'
    '{"action":"reflect","summary":"检查候选交付","arguments":{"candidate":"这里放完整交付正文"}}。'
    '应用会独立检查该正文；不能自行写 passed=true。检查通过且任务清单完成后应用自动交付。'
)


# 新任务提供 32 轮；批准修订计划或显式有限收尾可增加预算，累计仍有硬上限。
def round_limit(state):
    return min(MAX_ROUND_LIMIT, max(INITIAL_ROUND_LIMIT, state.get('round_limit', INITIAL_ROUND_LIMIT)))


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')

    # 在写入 JSONB 前拒绝所有嵌套文字中的 NUL。
    @model_validator(mode='after')
    def safe_text(self):
        if '\\u0000' in self.model_dump_json():
            raise ValueError('文本不能包含空字符')
        return self


class CodeCheck(Strict):
    """Optional user-specified structural requirements. Counts exclude the header."""
    name: str = Field(min_length=1, max_length=69)
    rows: int | None = Field(default=None, ge=0, le=499999, strict=True)
    columns: int | None = Field(default=None, ge=1, le=2048, strict=True)

    @model_validator(mode='after')
    def validate_file(self):
        from app.sandbox.code_contract import OUTPUT_SLOT
        if not OUTPUT_SLOT.fullmatch(self.name):
            raise ValueError('invalid output name')
        if (self.rows is not None or self.columns is not None) and not self.name.endswith(('.csv','.xlsx')):
            raise ValueError('only tabular files support row or column counts')
        return self


class ConnectorSelection(Strict):
    service: Literal['github']
    binding_id: UUID
    resource_ids: list[str] = Field(min_length=1, max_length=1)
    actions: list[Literal['list_open_prs', 'get_pr_summary']] = Field(min_length=1, max_length=2)

    @model_validator(mode='after')
    def selected_scope(self):
        from app.integrations.github import REPO_ID

        if not REPO_ID.fullmatch(self.resource_ids[0]):
            raise ValueError('请选择一个有效仓库')
        if len(set(self.actions)) != len(self.actions) or 'list_open_prs' not in self.actions:
            raise ValueError('必须选择 PR 列表且不能重复授权')
        self.actions.sort()
        return self


class TaskCreate(Strict):
    integration_source_id: UUID | None = None
    connector_selections: list[ConnectorSelection] = Field(default_factory=list, max_length=1)
    code_mode: Literal['off', 'propose', 'requested'] = 'off'
    code_checks: list[CodeCheck] = Field(default_factory=list, max_length=10)
    selection: TurnSelection | None = None
    skill_arguments: dict[str, JsonValue] = Field(default_factory=dict, max_length=16)
    expected_expert_release_id: UUID | None = None
    expected_skill_release_id: UUID | None = None
    expected_workspace_revision: int | None = Field(default=None, ge=0, strict=True)
    expected_permission_revision: int | None = Field(default=None, ge=0, strict=True)
    client_request_id: UUID
    content: str = Field(min_length=1, max_length=20000)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=10)

    @model_validator(mode='after')
    def code_contract(self):
        if self.connector_selections and (
            self.integration_source_id or self.attachment_ids or self.code_mode != 'off'
            or self.skill_arguments or self.expected_skill_release_id or self.selection and self.selection.kind != 'expert'
        ):
            raise ValueError('仓库只读查询不能与外部材料、附件、编程或技能同时提交')
        if self.code_checks and (self.code_mode == 'off' or
                len({item.name.lower() for item in self.code_checks}) != len(self.code_checks)):
            raise ValueError('expected distinct outputs for a code task')
        return self

    # 拒绝重复附件标识，确保一次任务中的同一原件只绑定一次。
    @field_validator('attachment_ids')
    @classmethod
    def unique_attachments(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('附件不能重复')
        return value

    # 在运行创建前拒绝空白和数据库不能存储的 NUL。
    @field_validator('content')
    @classmethod
    def meaningful(cls, value):
        if not value.strip() or '\x00' in value:
            raise ValueError('请输入任务要求')
        return value.strip()


class TaskResponse(Strict):
    revision: int = Field(ge=0)
    decision: Literal['answer', 'approve', 'revise', 'allow_once', 'allow_run', 'allow_code_task', 'allow_code_step', 'deny']
    confirmation_digest: str | None = Field(None, pattern=r'^[0-9a-f]{64}$')
    text: str = Field(default='', max_length=12000)
    answers: dict[str, str | list[str]] = Field(default_factory=dict)


class Question(Strict):
    id: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(default_factory=list, max_length=6)
    multiple: bool = False


class PlanItem(Strict):
    id: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=240)
    acceptance: str = Field(min_length=1, max_length=600)
    status: Literal['pending', 'running', 'completed'] = 'pending'


class ReflectInput(Strict):
    candidate: str | None = Field(default=None, min_length=1, max_length=30000, strict=True)
    candidate_file_id: UUID | None = None

    # 拒绝只含空白的输入，避免将没有实际内容的值写入规划动作。
    @field_validator('candidate')
    @classmethod
    def meaningful(cls, value):
        if value is not None and not value.strip():
            raise ValueError('候选正文不能为空')
        return value

    # 检查反思请求的候选内容来源互斥，使校验器可以明确待审对象。
    @model_validator(mode='after')
    def one_candidate(self):
        if (self.candidate is None) == (self.candidate_file_id is None):
            raise ValueError('candidate 与 candidate_file_id 必须且只能提供一项')
        return self


class TaskChange(Strict):
    task_id: str = Field(min_length=1, max_length=40)
    status: Literal['pending', 'running', 'completed']
    evidence_action_ids: list[UUID] = Field(default_factory=list, max_length=40)


class LoopAction(Strict):
    action: Literal['ask', 'plan', 'tool', 'delegate', 'update_tasks', 'reflect', 'final', 'focus_tools']
    summary: str = Field(min_length=1, max_length=1000)
    questions: list[Question] = Field(default_factory=list, max_length=5)
    tasks: list[PlanItem] = Field(default_factory=list, max_length=12)
    changes: list[TaskChange] = Field(default_factory=list, max_length=12)
    name: str = Field(default='', max_length=64)
    task_id: str = Field(default='', max_length=40)
    arguments: dict = Field(default_factory=dict, description='reflect时必须为 {"candidate":"完整候选交付正文"}；tool/delegate使用其目录参数。')
    content: str = Field(default='', max_length=60000, description='final的完整正文；reflect应使用arguments.candidate。')


class CoordinatorAction(LoopAction):
    """第二版协议在控制动作到达执行器前校验所选动作。"""

    # 按动作类型检查必需字段、参数组合和清单约束，在派发前就拒绝不一致的决策。
    @model_validator(mode='after')
    def action_contract(self):
        if self.action == 'ask' and (not self.questions or len({q.id for q in self.questions}) != len(self.questions)):
            raise PydanticCustomError('ask_unique_questions_required', 'ask 需要非空且 id 唯一的 questions')
        if self.action == 'plan' and (not self.tasks or len({t.id for t in self.tasks}) != len(self.tasks)):
            raise PydanticCustomError('plan_unique_tasks_required', 'plan 需要非空且 id 唯一的 tasks')
        if self.action in {'tool', 'delegate'} and not self.name:
            raise PydanticCustomError('registered_tool_name_required', 'tool/delegate 必须提供目录中的 name')
        if self.action == 'update_tasks':
            if bool(self.changes) == bool(self.tasks) or self.arguments:
                raise PydanticCustomError('update_tasks_nonempty_top_level_changes_required',
                    'update_tasks 必须提供非空 changes；旧版顶层 tasks 可兼容，不能放在 arguments 中或同时提供两者')
            identifiers = [item.task_id for item in self.changes] if self.changes else [item.id for item in self.tasks]
            if len(set(identifiers)) != len(identifiers):
                raise PydanticCustomError('update_tasks_unique_ids_required', '每项任务只能更新一次')
        return self


class Reflection(Strict):
    passed: bool
    findings: list[str] = Field(max_length=12)
    next_action: str = Field(max_length=1000)
