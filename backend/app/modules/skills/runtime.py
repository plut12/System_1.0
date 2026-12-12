"""读取受信任的版本化 Skill 包，固定运行快照并激活所选技能。

包路径由服务端代码确定，模型输入不能指定加载路径。
"""
import hashlib
import re
from pathlib import Path

from app.integrations.models import ModelCallError

HARNESS_VERSION = '2.0'
PACKAGES = {'planning': 'manuscript-plan', 'drafting': 'manuscript-draft', 'reviewing': 'manuscript-review'}
ACADEMIC_PACKAGES = {name: name for name in ('academic-planner', 'academic-evidence', 'academic-synthesis', 'academic-writer', 'academic-reviewer')}
ROOT = Path(__file__).resolve().parent / 'builtin'


# 读取受控内置 Skill 包及参考资源，计算摘要并校验包目录，不执行任意用户路径。
def package(stage):
    name = (PACKAGES | ACADEMIC_PACKAGES)[stage]
    body = (ROOT / name / 'SKILL.md').read_text(encoding='utf-8')
    front, instructions = body.removeprefix('---\n').split('\n---\n', 1)
    # 内置资源只使用一组固定且受限的文档头字段。
    metadata = dict(re.findall(r'^([a-z-]+): (.+)$', front, re.M))
    attributes = {key: value.strip().strip('"\'') for key, value in re.findall(r'^  (version|stage): (.+)$', front, re.M)}
    if (metadata.get('name') != name or not metadata.get('description')
            or attributes.get('stage') != ('custom' if stage in ACADEMIC_PACKAGES else stage) or not re.fullmatch(r'\d+\.\d+', attributes.get('version', ''))):
        raise ModelCallError('AGENT_SKILL_PACKAGE_INVALID', '内置 Skill 包元数据不完整')
    reference = (ROOT / name / 'references' / 'output.md').read_text(encoding='utf-8')
    return {'name': name, 'description': metadata['description'], 'version': attributes['version'],
        'instructions': instructions.strip(), 'reference': reference.strip(),
        'sha256': hashlib.sha256((body + '\n' + reference).encode()).hexdigest()}


# 将运行依赖的 Skill 包、Harness 版本和摘要写入定义快照，保留历史执行依据。
def freeze_runtime(profile):
    """固定已提交的能力包内容，后续编辑、重启或显式重试均复用该快照。"""
    if profile.get('executor_key') == 'workbuddy':
        return profile
    if profile.get('harness') and profile.get('skill_packages'):
        return profile
    return {**profile, 'harness': {'version': HARNESS_VERSION, 'max_repairs': 1, 'max_calls_per_stage': 3},
        'skill_packages': {stage: package(stage) for stage in (ACADEMIC_PACKAGES if profile.get('executor_key', '').startswith('academic_') else PACKAGES)}}


# 按阶段激活冻结的技能内容，返回本次生成所需指令与来源元数据。
def activate(profile, stage):
    profile = freeze_runtime(profile or {})
    saved = profile['skill_packages'][stage]
    # 目录模块已按组织和角色校验数据库定义，并固定此次使用的版本。
    custom = next((skill for skill in profile.get('skills', []) if (skill['key'] == stage if stage in ACADEMIC_PACKAGES else skill['stage'] == stage)), None)
    return {**saved, 'display_name': custom['name'] if custom else saved['name'],
        'definition_version': custom['version'] if custom else None,
        'guidance': custom['instructions'] if custom else '',
        **({key: custom[key] for key in ('release_id', 'release_no', 'sha256') if key in custom} if custom else {})}
