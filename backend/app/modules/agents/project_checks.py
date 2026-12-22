"""项目经费复算及同口径字段核对。计算结果保留输入材料的出处。"""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Literal

from pydantic import Field, model_validator

from app.modules.agents.loop_contracts import Strict

BUDGET_TOOL = 'project_budget'
FIELD_TOOL = 'project_field_check'
MANAGED_TOOLS = {
    BUDGET_TOOL: ('funding', 'project-budget-indicators', 'R15'),
    FIELD_TOOL: ('core', 'project-evidence-audit', 'R12'),
}
CENT = Decimal('0.01')
CNY_UNITS = {'元': Decimal(1), '万元': Decimal(10000)}


def enabled(name: str, profile: dict) -> bool:
    if name not in MANAGED_TOOLS:
        return True
    _, key, code = MANAGED_TOOLS[name]
    return bool(profile.get('expert_release') and profile.get('package') and profile.get('key') == key
                and profile.get('research_code') == code and name in profile.get('tool_keys', ()))


class Amount(Strict):
    amount: Decimal = Field(ge=0, max_digits=16, decimal_places=6)
    unit: Literal['元', '万元']
    source: str = Field(min_length=1, max_length=240, pattern=r'\S')

    def yuan(self) -> Decimal:
        return (self.amount * CNY_UNITS[self.unit]).quantize(CENT, rounding=ROUND_HALF_UP)


class BudgetLine(Amount):
    item: str = Field(min_length=1, max_length=100, pattern=r'\S')


class BudgetInput(Strict):
    stage: Literal['测算', '申报', '已批准']
    lines: list[BudgetLine] = Field(min_length=1, max_length=30)
    stated_total: Amount | None = None
    ceiling: Amount | None = None

    def calculate(self) -> dict:
        rows = [{**line.model_dump(mode='json'), 'yuan': str(line.yuan())} for line in self.lines]
        subtotal = sum((line.yuan() for line in self.lines), Decimal('0.00'))
        result = {'stage': self.stage, 'lines': rows, 'subtotal_yuan': str(subtotal),
                  'note': '分项以人民币元四舍五入到分后汇总。未提供的分项、金额和制度条件仍待核。'}
        if self.stated_total:
            result['stated_total'] = {**self.stated_total.model_dump(mode='json'),
                                      'yuan': str(self.stated_total.yuan())}
            result['difference_from_stated_total_yuan'] = str(subtotal - self.stated_total.yuan())
        if self.ceiling:
            result['ceiling'] = {**self.ceiling.model_dump(mode='json'), 'yuan': str(self.ceiling.yuan())}
            result['subtotal_above_ceiling'] = subtotal > self.ceiling.yuan()
        return result


class FieldValue(Strict):
    value: str = Field(min_length=1, max_length=120, pattern=r'\S')
    source: str = Field(min_length=1, max_length=240, pattern=r'\S')
    unit: str = Field(default='', max_length=20)
    operator: Literal['=', '>', '≥', '<', '≤', '约'] = '='

    def normalized(self, kind: str) -> Decimal | date | str:
        value = self.value.strip()
        if kind == '日期':
            when = date.fromisoformat(value)
            if when.isoformat() != value:
                raise ValueError('日期请填写 YYYY-MM-DD')
            return when
        if kind in {'数值', '人民币金额'}:
            amount = Decimal(value)
            if not amount.is_finite() or amount.copy_abs() > Decimal('1e16'):
                raise ValueError('数值必须有限且绝对值不超过 1e16')
            if kind == '人民币金额':
                if self.unit not in CNY_UNITS:
                    raise ValueError('人民币金额需注明元或万元')
                return amount * CNY_UNITS[self.unit]
            return amount
        return value


class FieldInput(Strict):
    field: str = Field(min_length=1, max_length=100, pattern=r'\S')
    kind: Literal['数值', '人民币金额', '日期', '版本', '文字']
    same_scope: bool = Field(strict=True)
    draft: FieldValue
    evidence: FieldValue

    @model_validator(mode='after')
    def valid_values(self):
        try:
            self.draft.normalized(self.kind)
            self.evidence.normalized(self.kind)
        except InvalidOperation:
            raise ValueError('请填写原文中的十进制数值') from None
        return self

    def calculate(self) -> dict:
        comparable = self.same_scope and (self.kind == '人民币金额' or self.draft.unit == self.evidence.unit)
        result = {'field': self.field, 'draft': self.draft.model_dump(), 'evidence': self.evidence.model_dump()}
        if not comparable:
            return {**result, 'status': '待核口径'}
        draft = self.draft.normalized(self.kind)
        evidence = self.evidence.normalized(self.kind)
        same = draft == evidence and self.draft.operator == self.evidence.operator
        return {**result, 'status': '一致' if same else '差异', 'draft_normalized': str(draft),
                'evidence_normalized': str(evidence)}
