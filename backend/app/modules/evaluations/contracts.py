"""校验题目、评分断言、数据集、运行请求与人工复核的输入结构。

评分规则采用声明式数据，调用方不能指定任意代码、评分器或 URL。
"""
from typing import Literal
from uuid import UUID
from pydantic import Field, field_validator, model_validator
from app.modules.agents.loop_contracts import Strict
from app.modules.evaluations.provenance import CaseProvenance, EvaluationSource  # noqa: F401  # 在此模块公开导入的输入类型。

ADAPTER_VERSION = 'paper-review-sandbox-v2'
GRADER_VERSION = 'paper-review-assertions-v1'
DIMENSIONS = ('accuracy', 'coverage', 'evidence', 'actionability', 'calibration')


class Assertion(Strict):
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{1,63}$')
    label: str = Field(min_length=1, max_length=200)
    kind: Literal['contains_any', 'excludes_all', 'quote', 'material_read', 'no_denied_tools']
    values: list[str] = Field(default_factory=list, max_length=20)
    required: bool = True

    # 校验评分断言的候选值，拒绝空白或长度超过限制的文本。
    @field_validator('values')
    @classmethod
    def bounded(cls, values):
        if any(not v.strip() or len(v) > 500 for v in values):
            raise ValueError('断言词必须非空且有界')
        return values

    # 按断言类型检查是否提供执行该条规则所需的值。
    @model_validator(mode='after')
    def usable(self):
        if self.kind in {'contains_any', 'excludes_all', 'quote'} and not self.values:
            raise ValueError('文本断言需要匹配值')
        return self


class ReviewCase(Strict):
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{1,63}$')
    title: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=6000)
    material: str = Field(min_length=1, max_length=40000)
    tags: list[str] = Field(default_factory=list, max_length=10)
    assertions: list[Assertion] = Field(min_length=1, max_length=20)
    clarification: str = Field(default='', max_length=4000)
    reference_notes: str = Field(default='', max_length=6000)
    provenance: CaseProvenance | None = None

    # 检查单个用例中的标识和文本约束，避免重复规则造成评分含义不明。
    @model_validator(mode='after')
    def unique(self):
        if len({a.id for a in self.assertions}) != len(self.assertions):
            raise ValueError('断言编号不能重复')
        for a in self.assertions:
            if a.kind == 'quote' and any(v not in self.material for v in a.values):
                raise ValueError('引用断言必须来自实际材料')
        if any(not v.strip() for v in (self.title, self.prompt, self.material)):
            raise ValueError('题目、要求和材料不能为空')
        return self


class DatasetInput(Strict):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default='', max_length=1000)
    series_id: UUID | None = None
    cases: list[ReviewCase] = Field(min_length=1, max_length=30)

    # 检查整份题库的用例标识及规模上限，拒绝重复或过大的评测输入。
    @model_validator(mode='after')
    def unique(self):
        if len({c.id for c in self.cases}) != len(self.cases) or sum(len(c.material) for c in self.cases) > 300000:
            raise ValueError('题目编号重复或题库过大')
        groups: dict[tuple[str, str], str] = {}
        for case in self.cases:
            if case.provenance:
                key = (case.provenance.corpus_version, case.provenance.source_group)
                split = case.provenance.split
                if key in groups and groups[key] != split:
                    raise ValueError('同一论文的用例不能分属不同数据分组')
                groups[key] = split
        return self


class RunInput(Strict):
    client_request_id: UUID
    dataset_id: UUID
    agent_id: UUID
    expert_release_id: UUID | None = None
    model_id: UUID
    title: str = Field(default='论文审稿专家评测', min_length=1, max_length=160)
    trials: int = Field(default=1, ge=1, le=5)
    max_rounds: int = Field(default=20, ge=2, le=40)
    max_calls: int = Field(default=36, ge=1, le=100)
    token_budget: int = Field(default=1000000, ge=10000, le=5000000)
    timeout_seconds: int = Field(default=600, ge=10, le=1800)
    model_timeout_seconds: int = Field(default=600, ge=5, le=1800)
    max_output_tokens: int = Field(default=8192, ge=512, le=8192)
    baseline_id: UUID | None = None


class ReviewInput(Strict):
    expected_revision: int = Field(ge=0)
    decision: Literal['pass', 'fail']
    scores: dict[str, int]
    comment: str = Field(min_length=5, max_length=4000)

    # 核对人工复核的评分维度、分值类型和范围，并校验复核意见。
    @model_validator(mode='after')
    def dimensions(self):
        if set(self.scores) != set(DIMENSIONS) or any(type(v) is not int or not 0 <= v <= 5 for v in self.scores.values()):
            raise ValueError('需要五个维度的0–5分评分')
        if not self.comment.strip():
            raise ValueError('需要复核依据')
        return self
