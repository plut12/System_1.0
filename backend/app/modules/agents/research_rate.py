"""R07 的有界算术工具。只接收汇总计数，不打开文件，也不执行表达式。"""
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import Field, model_validator

from app.modules.agents.loop_contracts import Strict


def enabled(profile):
    return bool(profile.get('expert_release') and profile.get('package')
                and profile.get('research_code') == 'R07' and profile.get('key') == 'project-analysis'
                and 'research_rate' in profile.get('tool_keys', []))


class RateInput(Strict):
    total: int = Field(strict=True, gt=0, le=10**12)
    missing: int = Field(strict=True, ge=0, le=10**12)
    qualified: int = Field(strict=True, ge=0, le=10**12)
    denominator: Literal['valid', 'all']
    source: str = Field(min_length=1, max_length=200, pattern=r'\S')

    @model_validator(mode='after')
    def consistent(self):
        valid = self.total - self.missing
        if self.qualified > valid or (self.denominator == 'valid' and not valid):
            raise ValueError('缺测、合格数与总数不匹配，或有效样本分母为零')
        return self

    def calculate(self):
        valid = self.total - self.missing
        n = valid if self.denominator == 'valid' else self.total
        pct = (Decimal(self.qualified * 100) / n).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        return dict(**self.model_dump(), valid=valid, denominator_count=n, percent=str(pct),
                    formula=f'{self.qualified}/{n} × 100% ≈ {pct}%',
                    note='按输入汇总数复算，百分比保留两位小数。来源位置与计数仍须对照原表。')
