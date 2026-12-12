"""定义内置技能，并将专家执行器标识映射到实现及运行阶段名称。

运行时的有效目录以 PostgreSQL 中的记录为准。
"""
from dataclasses import dataclass

from app.modules.agents.manuscript.contracts import LABELS, STEPS
from app.modules.academic.catalog import LABELS as ACADEMIC_LABELS, ROLES, TASKS

ACADEMIC_AGENT_KEYS = tuple(value['executor'].replace('_', '-') for value in TASKS.values())
RETIRED_BUILTIN_AGENT_KEYS = (
    'manuscript', 'academic-proposal', 'academic-review', 'academic-paper',
    'academic-grant', 'academic-revision',
)


@dataclass(frozen=True)
class ExecutorSpec:
    key: str
    version: int
    stages: tuple[str, ...]
    skill_stages: tuple[str, ...] = ()
    skill_keys: tuple[str, ...] = ()
    workspace_path: str | None = None


EXECUTOR_SPECS = {
    'manuscript': ExecutorSpec('manuscript', 1, STEPS, ('planning', 'drafting', 'reviewing')),
    'workbuddy': ExecutorSpec('workbuddy', 1, ('executing',)),
    **{value['executor']: ExecutorSpec(value['executor'], 1,
        ('materials', 'evidence', 'synthesis', 'planning', 'drafting', 'reviewing', 'exporting'),
        skill_keys=tuple(ROLES)) for value in TASKS.values()},
}
EXECUTORS = {key: spec.version for key, spec in EXECUTOR_SPECS.items()}


# 按内置键查找已登记的执行器规格，供目录及运行选择同一实现。
def executor_spec(key: str) -> ExecutorSpec:
    return EXECUTOR_SPECS[key]


# 将内部阶段名映射为可读标签，未知阶段沿用原标识以便定位。
def stage_label(name: str) -> str:
    return LABELS.get(name, ACADEMIC_LABELS.get(name.split(':', 1)[0], name))


SKILL_SEEDS = [
    {'key': 'manuscript-plan', 'name': '文稿提纲规划', 'stage': 'planning', 'description': '整理写作目标、读者和证据，规划文稿章节。',
     'instructions': '围绕写作目的、读者和参考事实组织提纲，确保各章节职责清晰，避免重复。'},
    {'key': 'manuscript-draft', 'name': '文稿正文起草', 'stage': 'drafting', 'description': '按提纲起草段落、列表和普通表格。',
     'instructions': '按提纲组织完整内容，优先使用参考材料中的事实，缺少依据的内容明确写待核实。'},
    {'key': 'manuscript-review', 'name': '文稿审校修订', 'stage': 'reviewing', 'description': '检查逻辑、措辞、重复和待核实内容。',
     'instructions': '核对事实来源、逻辑与表达，删除重复和空话，保留必要的待核实提示。'},
]
