"""定义内置专家的初始数据，并将执行器标识映射到实现及运行阶段名称。

运行时的有效目录以 PostgreSQL 中的记录为准。
"""
from dataclasses import dataclass

from app.modules.agents.manuscript.contracts import LABELS, STEPS, VERSION_ID
from app.modules.academic.catalog import LABELS as ACADEMIC_LABELS, ROLES, TASKS

CATALOG = [{
    'key': 'manuscript', 'name': '文稿生成', 'subtitle': '从写作要求到完整文稿',
    'version': '1.0', 'version_id': str(VERSION_ID), 'category': '内容创作', 'icon': 'file-pen',
    'description': '梳理提纲、起草正文并审校修订，生成可编辑 DOCX 和 PDF。支持在会话中继续提出修改要求。',
    'tags': ['报告与方案', '总结与发言稿', 'DOCX / PDF'],
    'abilities': ['围绕目的、读者和参考材料规划提纲', '起草段落、列表与普通表格，检查逻辑和待核实内容', '接续上一轮终稿修订，并导出 DOCX 与 PDF'],
    'steps': [{'key': name, 'label': LABELS[name]} for name in STEPS],
    'examples': ['帮我写一份海工项目阶段工作总结，重点说明已完成事项、问题和下一阶段安排。',
                 '根据我提供的事实材料，起草一份面向项目负责人的实施方案。',
                 '帮我准备一篇简洁的项目汇报发言稿，缺少数据的地方标记待核实。'],
}]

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


ACADEMIC_AGENTS = [{
    'key': value['executor'].replace('_', '-'), 'name': value['name'], 'executor_key': value['executor'],
    'executor_version': 1, 'subtitle': '模板、材料与证据驱动的学术创作', 'category': '学术创作', 'icon': 'file-pen',
    'description': value['description'], 'instructions': value['description'] + '缺少的证据明确标记，不能编造数据或引文。',
    'tags': ['学术创作', '版本化模板', '证据核查'], 'abilities': [value['description'], '确认提纲后逐章生成，可锁定、修改并导出版本'],
    'examples': ['基于我提供的真实资料，帮助我完成学术写作。'],
} for value in TASKS.values()]
SKILL_SEEDS = [
    {'key': 'manuscript-plan', 'name': '文稿提纲规划', 'stage': 'planning', 'description': '整理写作目标、读者和证据，规划文稿章节。',
     'instructions': '围绕写作目的、读者和参考事实组织提纲，确保各章节职责清晰，避免重复。'},
    {'key': 'manuscript-draft', 'name': '文稿正文起草', 'stage': 'drafting', 'description': '按提纲起草段落、列表和普通表格。',
     'instructions': '按提纲组织完整内容，优先使用参考材料中的事实，缺少依据的内容明确写待核实。'},
    {'key': 'manuscript-review', 'name': '文稿审校修订', 'stage': 'reviewing', 'description': '检查逻辑、措辞、重复和待核实内容。',
     'instructions': '核对事实来源、逻辑与表达，删除重复和空话，保留必要的待核实提示。'},
]
