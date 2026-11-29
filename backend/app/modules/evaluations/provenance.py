"""校验评测样本的论文来源和版本元数据，供题库保留证据出处。"""
from typing import Literal
from pydantic import Field
from app.modules.agents.loop_contracts import Strict


class EvaluationSource(Strict):
    role: Literal['manuscript', 'review']
    url: str = Field(pattern=r'^https://', max_length=1000)
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    attribution: str = Field(min_length=1, max_length=1000)
    locator: str = Field(min_length=1, max_length=500)
    license: str = Field(min_length=1, max_length=100)


class CaseProvenance(Strict):
    corpus_version: str = Field(min_length=1, max_length=100)
    source_group: str = Field(pattern=r'^[a-z][a-z0-9_-]{1,63}$')
    split: Literal['development', 'validation', 'holdout']
    material_kind: Literal['public_preprint_excerpt', 'versioned_arxiv_excerpt']
    annotation_status: Literal['curated_pending_expert_review']
    sources: list[EvaluationSource] = Field(min_length=2, max_length=10)


