"""自规划循环的能力白名单；没有 shell、动态导入或跨成员文件访问。"""
import asyncio
import hashlib
import io
import json
import re
from typing import Literal
from uuid import UUID
from xml.etree import ElementTree

import httpx
from fastapi import HTTPException
from pydantic import Field, ValidationError, field_validator, model_validator
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.catalog import Agent, Skill
from app.models.entities import FileAsset
from app.models.tasks import TaskAction
from app.modules.agents.loop_contracts import Strict, ReflectInput
from app.modules.agents.material_memory import MaterialNote
from app.modules.agents import funding_policy, project_checks, research_rate
from app.services import definition_catalog as definitions, chat_skills, expert_releases, team_runs


class Search(Strict):
    query: str = Field(min_length=1, max_length=300)
    source: Literal['arxiv', 'crossref', 'wikipedia', 'github'] = 'arxiv'
    limit: int = Field(default=5, ge=1, le=8)

    # 空白检索词不能退化成整个资料源的最新列表。
    @field_validator('query')
    @classmethod
    def meaningful_query(cls, value):
        if not value.strip():
            raise ValueError('请输入检索词')
        return value.strip()


class ReadFile(Strict):
    file_id: UUID | None = None
    local_node_id: UUID | None = None
    sha256: str | None = Field(default=None, pattern='^[0-9a-f]{64}$')
    offset: int = Field(default=0, ge=0, strict=True)
    max_characters: int = Field(default=10000, ge=500, le=12000, strict=True)

    @model_validator(mode='after')
    def selected_version(self):
        if (self.file_id is None) == (self.local_node_id is None) or bool(self.local_node_id) != bool(self.sha256):
            raise ValueError('请选择一个文件 ID，或提供本地条目 ID 和清单中的 SHA-256')
        return self


class ListFiles(Strict):
    q: str = Field(default='', max_length=200)
    parent_id: UUID | None = None
    page: int = Field(default=1, ge=1, le=100000, strict=True)


class SaveFile(Strict):
    name: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=60000)


class Delegate(Strict):
    task: str = Field(min_length=1, max_length=6000)
    context: str = Field(default='', max_length=12000)
    title: str = Field(default='任务报告', min_length=1, max_length=120)
    target_length: int = Field(default=1800, ge=300, le=6000)


class SkillInput(Strict):
    skill_key: str = Field(min_length=1, max_length=64)
    task: str = Field(min_length=1, max_length=6000)
    context: str = Field(default='', max_length=12000)


class LoadSkill(Strict):
    skill_key: str = Field(min_length=1, max_length=64)
    release_id: UUID | None = None


class PackageResource(Strict):
    path: str = Field(min_length=1, max_length=256)
    skill_key: str = Field(default='', max_length=64)


class WriteDocumentSection(Strict):
    title: str = Field(min_length=1, max_length=120)
    instructions: str = Field(min_length=1, max_length=6000)
    target_characters: int = Field(ge=300, le=6000)
    source_action_ids: list[UUID] = Field(default_factory=list, max_length=24)

    # 去除字段首尾空白，拒绝空的章节写作参数。
    @field_validator('title', 'instructions')
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError('标题和写作要求不能为空')
        return value.strip()

    # 拒绝重复的来源动作标识，保证同一证据不会重复占用章节引用额度。
    @field_validator('source_action_ids')
    @classmethod
    def unique_sources(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('来源动作不能重复')
        return value


class AssembleDocument(Strict):
    title: str = Field(min_length=1, max_length=120)
    section_action_ids: list[UUID] = Field(min_length=1, max_length=40)

    # 规范化组稿文本字段，拒绝只含空白的参数。
    @field_validator('title')
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError('标题不能为空')
        return value.strip()

    # 检查组稿请求的章节文件标识唯一，防止同一章节被重复拼接。
    @field_validator('section_action_ids')
    @classmethod
    def unique_sections(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('章节动作不能重复')
        return value


class ExportInput(Strict):
    action_id: UUID | None = None
    source_action_id: UUID | None = None
    file_id: UUID | None = None
    message_id: UUID | None = None
    conversation_file_id: UUID | None = None
    format: Literal['docx', 'pdf']

    # 校验输出来源的互斥关系，确保一次导出明确指定一个来源。
    @model_validator(mode='after')
    def one_source(self):
        if sum(value is not None for value in (self.action_id, self.source_action_id, self.file_id, self.message_id, self.conversation_file_id)) != 1:
            raise ValueError('请选择一个来源动作或Markdown文件')
        return self


TOOL_SCHEMAS = {'research_rate': research_rate.RateInput,
                project_checks.BUDGET_TOOL: project_checks.BudgetInput,
                project_checks.FIELD_TOOL: project_checks.FieldInput,
                'record_material_note': MaterialNote, 'web_search': Search, 'read_file': ReadFile, 'list_files': ListFiles, 'save_markdown': SaveFile,
                'execute_skill': SkillInput, 'export_document': ExportInput,
                'write_document_section': WriteDocumentSection, 'assemble_document': AssembleDocument,
                'load_skill': LoadSkill, 'read_package_resource': PackageResource, team_runs.TOOL: team_runs.TeamDispatch}
TOOL_PERMISSIONS = {'research_rate': {'agents:use'}, 'record_material_note': {'files:read'}, 'web_search': set(),
                    project_checks.BUDGET_TOOL: {'agents:use'}, project_checks.FIELD_TOOL: {'agents:use'},
                    'list_files': {'files:read'}, 'read_file': {'files:read'},
                    'save_markdown': {'files:write'}, 'execute_skill': {'skills:use'}, 'export_document': {'files:write'},
                    'write_document_section': {'files:write'}, 'assemble_document': {'files:write'},
                    'load_skill': {'skills:use'}, 'read_package_resource': {'skills:use'}, team_runs.TOOL: {'agents:use'},
                    'csv_statistics': {'files:read', 'files:write', 'execution:sandbox_run'}}
TOOL_DESCRIPTIONS = {
    project_checks.BUDGET_TOOL: '按同一阶段合计人民币分项。传 stage、lines，每行给 item、amount、unit、source，'
                                '可选已明确的 stated_total 和 ceiling。只核算给定分项，不补估缺项。',
    project_checks.FIELD_TOOL: '比较稿件和原件中已定位的单个字段。传 field、kind、same_scope、draft 和 evidence，'
                               '两侧填文档页段 source 和原值 value，必要时填 unit 与 operator。口径不同或不明置 same_scope=false。',
    'research_rate': '仅复算给定汇总数。total 总数、missing 缺测数、qualified 合格数，denominator 为 valid（剔除缺测）或 all（全体），source 写表名、版本和行列位置。不得推测缺失输入。',
    'record_material_note': '保存可追溯材料笔记；arguments={source_action_id,quote,finding}。来源为本任务成功read_file动作，quote必须逐字来自该段原文，finding是待核实解读，不能当成已验证事实。',
    'web_search': '从 arxiv/crossref/wikipedia/github 检索公开资料。arguments={query,source,limit}，需用户允许联网；返回真实标题、摘要和来源链接。arxiv 普通关键词按 AND 组合，短语加双引号，也支持 all:/ti:/abs: 等原生布尔表达式；不要把年份当普通关键词。学术自然语言查询可选 crossref。空结果应简化检索条件或换源；来源连续失败或重复返回相同条目时必须换源。',
    'list_files': '列出本次可读取的文件，支持 q、parent_id、page。不指定 parent_id 时，同时从已绑定电脑查询 local_files 相对路径清单。每类每页最多40项。',
    'read_file': '读取项目文件或本次附件用 {file_id}。读取 list_files 返回的电脑文件用 {local_node_id,sha256}，照抄清单标识和摘要，连接器按需同步。支持PDF、DOCX、XLSX、PPTX、文本、CSV及图片OCR。可选 offset、max_characters，每次500至12000字符，默认10000。长文按 next_offset 继续。',
    'save_markdown': '将正文新建为本人文件空间的 Markdown 交付物；arguments={name,content}，不会覆盖原文件，由执行权限策略决定是否确认。',
    'execute_skill': '执行目录中一个纯文本 Skill；arguments={skill_key,task,context}，返回真实模型结果。',
    'write_document_section': '独立纯文本生成一个完整章节并保存Markdown；arguments={title,instructions,target_characters,source_action_ids?}，target_characters为300..6000，来源为本任务成功web_search/read_file/record_material_note动作，省略则使用已有证据；附件保留文件hash与原文偏移；返回文件ID、hash及摘要，不在决策JSON中写正文。由执行权限策略决定是否确认。',
    'assemble_document': '按顺序读取本任务成功write_document_section动作的完整文件，组合成一篇Markdown；arguments={title,section_action_ids}，动作ID唯一，最多40节。返回完整文件ID、hash、长度，不使用截断观察。由执行权限策略决定是否确认。',
    'export_document': '将本任务已保存的完整Markdown导出DOCX/PDF；arguments={file_id,format}。也兼容已完成文稿子代理的{action_id,format}或{source_action_id,format}，来源三选一。由执行权限策略决定是否确认。',
    'load_skill': '加载目录内一个Skill的冻结规程，不发起额外生成。arguments={skill_key,release_id?}；候选附带 release_id 时必须原样提供。',
    'read_package_resource': '只读当前专家包或已获准Skill包的文本资源。arguments={path,skill_key?}；path使用package资源索引中的精确相对路径，不能使用服务器路径。',
    team_runs.TOOL: '提交受控团队批次。arguments={jobs:[{id,member_key,task,context,after,required}]}。'
                    'member_key采用可用成员的key。一个批次最多6步，after是本批次成员任务ID。'
                    '成员仅读显式材料及已完成依赖结果，无文件、联网和二次委派。'}


def skill_in_expert_scope(row: Skill, profile: dict) -> bool:
    return any(skill['id'] == str(row.id) for skill in profile.get('skills', []))


# 只向模型列出权限允许且已有执行实现的工具、专家和纯文本技能。
def available(db, org, allowed, *, profile=None, tool_scope=None, discover_catalog=True):
    profile = profile or {}
    published = bool(profile.get('expert_release'))
    tools = [{'name': key, 'description': TOOL_DESCRIPTIONS[key],
              'parameters': TOOL_SCHEMAS[key].model_json_schema() if key in TOOL_SCHEMAS else
                  {'type': 'object', 'properties': {}, 'additionalProperties': False}}
             for key, permissions in TOOL_PERMISSIONS.items()
             if key != 'csv_statistics' and permissions.issubset(allowed) and (tool_scope is None or key in tool_scope) and
             (key != 'research_rate' or research_rate.enabled(profile)) and
              project_checks.enabled(key, profile) and
             (team_runs.enabled(profile) if key == team_runs.TOOL else not published or key in profile['tool_keys'])]
    if tool_scope is not None:
        return tools, [], []
    if published:
        agents = []
        if 'agents:use' in allowed:
            for role in expert_releases.team_members(profile):
                try:
                    definitions.check_snapshot(db, org, expert_releases.member_profile(profile, role), allowed)
                except ModelCallError:
                    continue
                agents.append({k: role[k] for k in ('key', 'name', 'source_name') if k in role})
        skills = [{key: item[key] for key in ('key', 'name', 'description', 'source_name') if item.get(key)}
                  for item in profile['skills']
                  if 'skills:use' in allowed and set(item['required_permissions']).issubset(allowed)]
        return [item for item in tools if agents or item['name'] != team_runs.TOOL], agents, skills
    agents = [{'key': 'research', 'name': '资料分析子代理'}, {'key': 'reviewer', 'name': '独立审阅子代理'}]
    if 'skills:use' in allowed:
        member_keys = {item['key'] for item in (profile or {}).get('package', {}).get('agents', [])}
        for row in db.scalars(select(Agent).where(Agent.org_id == org, Agent.is_enabled, Agent.deleted_at.is_(None))):
            if not row.is_visible and row.key not in member_keys:
                continue
            if row.key == (profile or {}).get('key'):
                continue
            if row.published_release_id:
                if 'agents:use' not in allowed:
                    continue
                release = expert_releases.own(db, row, row.published_release_id)
                try:
                    expert_releases.checked_profile(db, row, release, allowed)
                except ModelCallError:
                    continue
                card = release.snapshot['card']
                agents.append({field: card[field] for field in ('key', 'name', 'description')})
            elif row.executor_key in {'manuscript', 'workbuddy'} and definitions.executable(row, definitions.linked(db, row), allowed):
                agents.append({'key': row.key, 'name': row.name, 'description': row.description})
    skills = []
    if 'skills:use' in allowed:
        skills = [{key: item[key] for key in ('key', 'name', 'description')} for item in profile.get('skills', [])
                  if set(item['required_permissions']).issubset(allowed)]
        if discover_catalog:
            from types import SimpleNamespace

            skills.extend({key: item[key] for key in ('key', 'name', 'description')}
                          for item in chat_skills.choices(db, SimpleNamespace(org_id=org, permissions=allowed))
                          if item['chat_available'] and (item.get('runtime') or {}).get('mode') != 'tool_guided'
                          and item['key'] not in {entry['key'] for entry in skills})
    return tools, agents, skills


# 旧检查点沿用当时的显式审批节点。
# 识别涉及外部检索、文件写入和导出等需要进入审批判断的工具。
def needs_approval(name):
    return name in {'web_search', 'save_markdown', 'write_document_section', 'assemble_document', 'export_document'}


def frozen_skill(db, run, row):
    """本轮执行固定所用方法，数据库中的最新记录只用于核对其使用权限。"""
    candidates = list((run.request.get('_expert') or {}).get('skills', []))
    if default := run.request.get('_default_skill'):
        candidates.append(default)
    if saved := run.request.get('_selection', {}).get('_skill'):
        candidates.insert(0, saved)
    for previous in db.scalars(select(TaskAction).where(TaskAction.org_id == run.org_id,
            TaskAction.owner_id == run.owner_id, TaskAction.run_id == run.id,
            TaskAction.name.in_(['load_skill', 'execute_skill', 'read_package_resource']))
            .order_by(TaskAction.position)):
        if previous.arguments.get('_skill'):
            candidates.append(previous.arguments['_skill'])
    if saved := next((saved for saved in candidates if saved.get('id') == str(row.id)), None):
        return saved
    if row.uses_releases:
        from app.services.skill_releases import find, snapshot
        release = find(db, row, row.active_release_id)
        if not release or release.revoked_at:
            raise ModelCallError('SKILL_RELEASE_UNAVAILABLE', '该技能暂无可用的发布版本')
        return snapshot(release)
    return chat_skills.freeze(row)


# 验证参数并在事务内冻结定义，模型不能自行传入内部指令快照或动态执行器。
def validate_action(db, run, action, allowed):
    from app.modules.skills import guided

    funding_policy.check_action(run.request, getattr(run, 'state', None), action.action, action.name, action.arguments)
    if run.request.get('_lark_skill'):
        if action.action == 'tool':
            from app.services import lark_tasks
            return lark_tasks.parse(db, run, action.name, action.arguments, allowed)[0]
        if action.action != 'reflect' or action.name or action.arguments.get('candidate_file_id'):
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '飞书技能任务仅支持专用工具和文本审阅')
    if run.request.get('_connector_grant'):
        if action.action == 'tool':
            from app.services.connector_tasks import arguments as connector_arguments
            return connector_arguments(db, run, action.name, action.arguments, allowed)
        if action.action != 'reflect' or action.arguments.get('candidate_file_id') or action.name:
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '本轮仅支持 GitHub 只读查询和文本审阅')
    if action.name == 'csv_statistics':
        bound = run.request.get('_sandbox_input')
        if (action.action != 'tool' or not bound or run.request.get('_selection', {}).get('action') != action.name
                or not TOOL_PERMISSIONS[action.name].issubset(allowed)
                or action.arguments != {key: value for key, value in bound.items() if not key.startswith('_')}):
            raise ModelCallError('TASK_TOOL_ARGUMENTS', 'CSV 计算需要成员显式选定并固定一份原件')
        return dict(bound)
    workflow = guided.bound(run.request)
    sources = None
    if workflow:
        guided.check_action(run, action.action, action.name, action.arguments)
        scope, sources = guided.policy_tools(db, run.org_id, run.request, run.state)
        if action.action == 'tool' and action.name not in scope:
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '组织策略限制当前工具')
    root = run.request.get('_expert') or {}
    published = bool(root.get('expert_release'))
    if action.name == 'research_rate' and not research_rate.enabled(root):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '本次任务未提供汇总复算工具')
    if action.action == 'tool' and not project_checks.enabled(action.name, root):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '本次任务未提供该项目核对工具')
    if (published and action.action == 'tool' and action.name not in root['tool_keys']
            and action.name != team_runs.TOOL):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '此工具未纳入专家的发布版本')
    if action.name == 'read_knowledge_excerpt' and action.action == 'tool':
        refs = run.request.get('handoff', {}).get('refs', [])
        number = action.arguments.get('number')
        if (set(action.arguments) != {'number'} or type(number) is not int or not 1 <= number <= len(refs)
                or 'rag:read' not in allowed):
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '只能读取本次交接的知识引文')
        return {'number': number}
    if action.action == 'reflect':
        # 旧版或模型生成的反思响应可能将候选答案放在 content 字段。
        # 仅规范化字段位置，随后仍须交给实际审阅器检查。
        arguments = action.arguments
        if not arguments and action.content:
            arguments = {'candidate': action.content}
        try:
            values = ReflectInput.model_validate(arguments).model_dump(mode='json', exclude_none=True)
            if action.content and action.content != values.get('candidate'):
                raise ValueError('反思正文冲突')
            if workflow:
                guided.check_candidate(workflow, values)
            return values
        except (ValidationError, ValueError):
            raise ModelCallError('TASK_REFLECTION_ARGUMENTS',
                '反思动作缺少有效候选正文或字段冲突。请使用 action="reflect"，'
                'arguments={"candidate":"完整交付正文"}或{"candidate_file_id":"已保存Markdown文件UUID"}二选一；arguments.candidate 必须为1至30000字符的非空字符串，'
                '不要提供passed或其他参数；content若存在须与candidate完全相同。') from None
    try:
        if action.action == 'tool' and action.name == team_runs.TOOL:
            return team_runs.validate(db, run, action.arguments, allowed)
        if action.action == 'delegate':
            if team_runs.enabled(root):
                raise ModelCallError('TASK_TOOL_ARGUMENTS', '并行团队请通过 delegate_team 派发成员任务')
            values = Delegate.model_validate(action.arguments).model_dump(mode='json')
            saved = next((item for item in expert_releases.team_members(root) if item['key'] == action.name), None)
            if published and (not saved or 'agents:use' not in allowed):
                raise ValueError()
            if published or action.name not in {'research', 'reviewer'} or run.request.get('_selection', {}).get('action') == 'delegate':
                if not published and 'skills:use' not in allowed:
                    raise ValueError()
                row = definitions.by_key(db, run.org_id, action.name)
                if not row.is_visible and not saved:
                    raise ValueError()
                if row.executor_key not in {'manuscript', 'workbuddy'} or row.key == root.get('key'):
                    raise ValueError()
                if saved:
                    if str(row.id) != str(saved['id']):
                        raise ValueError()
                    values['_definition'] = expert_releases.member_profile(root, saved)
                    definitions.check_snapshot(db, run.org_id, values['_definition'], allowed)
                else:
                    pinned = run.request.get('_selection', {}).get('_definition')
                    if pinned and pinned['key'] == row.key:
                        definitions.check_snapshot(db, run.org_id, pinned, allowed)
                        values['_definition'] = pinned
                    elif row.published_release_id:
                        if 'agents:use' not in allowed:
                            raise ValueError()
                        release = expert_releases.own(db, row, row.published_release_id)
                        values['_definition'] = expert_releases.checked_profile(db, row, release, allowed)
                    else:
                        values['_definition'] = definitions.snapshot(db, row, allowed)
            return values
        if action.name not in TOOL_PERMISSIONS or not TOOL_PERMISSIONS[action.name].issubset(allowed):
            raise ValueError()
        values = TOOL_SCHEMAS[action.name].model_validate(action.arguments).model_dump(mode='json', exclude_none=True)
        if action.name == 'read_file' and values.get('local_node_id'):
            from app.modules.agents.local_workspace_files import checked_node
            checked_node(db, run, values)
        elif action.name == 'read_file':
            from app.modules.agents.workspace_scope import permitted_file
            entry = permitted_file(db, run.org_id, run.owner_id, run.request, db.get(FileAsset, UUID(values['file_id'])))
            if entry:
                values['_workspace_entry_id'] = str(entry.id)
        if action.name == 'export_document' and (values.get('message_id') or values.get('conversation_file_id')):
            chosen = run.request.get('_selection', {})
            if (chosen.get('action') != 'export_document' or chosen.get('source_message_id') != values.get('message_id')
                    or chosen.get('source_file_id') != values.get('conversation_file_id')
                    or chosen['key'] != 'export-' + values['format']):
                raise ValueError()
        if action.name == 'record_material_note':
            from app.modules.agents.material_memory import freeze_note
            values['_material_note'] = freeze_note(db, run, values)
        if action.name == 'web_search':
            if sources is not None and values['source'] not in sources:
                raise ModelCallError('TASK_TOOL_ARGUMENTS', '组织策略未允许该资料来源')
            if run.state.get('search_health', {}).get(values['source'], {}).get('blocked'):
                raise ModelCallError('TASK_TOOL_ARGUMENTS', '此资料源已连续失败或没有新结果，本任务暂停该来源；请从 search_status 中选择未暂停来源，或向用户说明证据限制')
        if action.name in {'execute_skill', 'load_skill'} or (action.name == 'read_package_resource' and values.get('skill_key')):
            from app.modules.skills.discovery import allowed_candidate, materialize

            if '_auto_skill_candidates' in run.request:
                saved = next((item for item in run.request['_auto_skill_candidates'] if item['key'] == values['skill_key']
                              and item['release_id'] == values.get('release_id')), None)
                if action.name != 'load_skill' or not saved:
                    raise ModelCallError('SKILL_AUTO_UNAVAILABLE', '只能加载本任务冻结的自动候选及其精确发布 ID')
                allowed_candidate(db, run, saved, allowed)
                return {**values, '_skill': materialize(db, run.org_id, saved, allowed), '_auto_skill': True}
            if published and values['skill_key'] not in {item['key'] for item in root['skills']}:
                raise ValueError()
            row = db.scalar(select(Skill).where(Skill.org_id == run.org_id, Skill.key == values['skill_key'],
                Skill.is_enabled, Skill.deleted_at.is_(None)))
            if not row:
                raise ValueError()
            linked = skill_in_expert_scope(row, root)
            if not (linked or (row.is_visible and chat_skills.is_public(db, row))):
                raise ValueError()
            values['_skill'] = frozen_skill(db, run, row)
            if values.get('release_id') and values['release_id'] != values['_skill'].get('release_id'):
                raise ModelCallError('SKILL_VERSION_CHANGED', '技能绑定版本与请求不一致')
            if guided.config(values['_skill']).get('mode') in {'tool_guided', 'stage'} and not (workflow or linked):
                raise ValueError()
            explicit = run.request.get('_selection', {}).get('_skill') or run.request.get('_default_skill') or {}
            if values['_skill'].get('release_id') and not linked and not workflow and explicit.get('id') != str(row.id):
                raise ModelCallError('SKILL_AUTO_UNAVAILABLE', '此技能仅能通过显式选版或冻结的自动候选使用')
            if not values['_skill'].get('chat_available', True) and action.name == 'execute_skill':
                raise ValueError()
            if guided.is_guided(values['_skill']) and action.name == 'execute_skill':
                raise ValueError()
            check_skill_access(db, run, values['_skill'], allowed)
            if not values['_skill'].get('_dependencies_used'):
                values['_skill'] = materialize(db, run.org_id, values['_skill'], allowed)
            if action.name == 'load_skill' and len(values['_skill']['instructions']) > 24000:
                raise ModelCallError('TASK_SKILL_TOO_LARGE', '技能正文超过本次方法加载上限，请拆分技能后重试')
        if action.name == 'read_package_resource':
            from app.modules.workbuddy.runtime import resource_text
            if values.get('skill_key'):
                saved = values['_skill']
                if saved.get('resource_index'):
                    from app.services.skill_releases import resource

                    selected = resource(db, run.org_id, saved, values['path'])
                    previous = list(db.scalars(select(TaskAction.result).where(TaskAction.org_id == run.org_id,
                        TaskAction.run_id == run.id, TaskAction.name == 'read_package_resource',
                        TaskAction.status == 'completed')))
                    if len(previous) >= 16 or sum(item.get('size', 0) for item in previous) + selected['size'] > 64000:
                        raise ModelCallError('TASK_PACKAGE_RESOURCE_TOO_LARGE', '本任务的技能资源读取预算已用完')
                    values['_versioned_resource'] = True
                    return values
                package = {'resources': saved.get('resources', {}),
                           'sha256': (saved.get('resource') or {}).get('sha256')}
            else:
                package = run.request.get('_expert', {}).get('package', {})
                if not package:
                    raise ValueError()
            values['_resource'] = resource_text(package, values['path'])
        return values
    except (ValidationError, ValueError, KeyError, HTTPException):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '能力不存在、参数不合法或没有使用权限') from None


# 每次真正调用前复核文件、技能或专家权限；撤销发生后不沿用旧授权快照。
def check_access(db, run, action, allowed):
    from app.modules.skills import guided

    funding_policy.check_action(run.request, run.state, action.kind, action.name,
                                action.arguments, code='TASK_ACCESS_REVOKED')
    if run.request.get('_lark_skill'):
        from app.services import lark_tasks
        return lark_tasks.check_action(db, run, action, allowed)
    if run.request.get('_connector_grant'):
        if action.kind == 'reflect' and action.name == 'reflect' and not action.arguments.get('candidate_file_id'):
            return
        if action.kind != 'tool':
            raise ModelCallError('TASK_ACCESS_REVOKED', '仓库任务禁止委派或访问其他工具')
        from app.services.connector_tasks import arguments as connector_arguments
        values = {k: v for k, v in action.arguments.items() if k not in {'summary', 'task_id'}}
        connector_arguments(db, run, action.name, values, allowed)
        return
    guided.check_action(run, action.kind, action.name, action.arguments)
    root = run.request.get('_expert') or {}
    published = bool(root.get('expert_release'))
    if action.kind == 'tool' and action.name == 'research_rate' and not research_rate.enabled(root):
        raise ModelCallError('TASK_ACCESS_REVOKED', '当前版本未提供汇总复算工具')
    if action.kind == 'tool' and not project_checks.enabled(action.name, root):
        raise ModelCallError('TASK_ACCESS_REVOKED', '当前版本未提供该项目核对工具')
    if (published and action.kind == 'tool' and action.name not in root['tool_keys']
            and not (action.name == team_runs.TOOL and team_runs.enabled(root))):
        raise ModelCallError('TASK_ACCESS_REVOKED', '该工具不属于专家发布版本')
    if action.name == 'export_document' and (action.arguments.get('message_id') or action.arguments.get('conversation_file_id')):
        selected_export_source(db, run, action.arguments, allowed)
    needed = ({'rag:read'} if action.name == 'read_knowledge_excerpt' and run.request.get('handoff')
              else TOOL_PERMISSIONS.get(action.name, {'__unregistered__'}))
    if action.kind == 'tool' and not needed.issubset(allowed):
        raise ModelCallError('TASK_ACCESS_REVOKED', '当前工具使用权限已撤销')
    if action.name == 'csv_statistics':
        from app.modules.agents.sandbox_execution import check_access as check_sandbox

        check_sandbox(db, run, action)
    if action.arguments.get('candidate_file_id') or (action.name == 'export_document' and action.arguments.get('file_id')):
        from app.modules.agents.document_workspace import artifact_metadata
        if action.kind == 'reflect' and 'files:read' not in allowed:
            raise ModelCallError('TASK_ACCESS_REVOKED', '文件读取权限已撤销')
        artifact_metadata(db, run, action.arguments.get('candidate_file_id') or action.arguments['file_id'])
    if action.kind == 'tool' and action.name == 'read_file' and action.arguments.get('local_node_id'):
        from app.modules.agents.local_workspace_files import checked_node
        pinned = action.result.get('_local_input')
        if pinned:
            from app.modules.agents.workspace_scope import permitted_file
            file = db.get(FileAsset, UUID(pinned['file_id']))
            permitted_file(db, run.org_id, run.owner_id, run.request, file,
                           expected_entry=pinned['_workspace_entry_id'], frozen_source_sha=action.arguments['sha256'])
        else:
            checked_node(db, run, action.arguments)
    if action.kind == 'tool' and action.name == 'read_file' and action.arguments.get('file_id'):
        from app.modules.agents.workspace_scope import permitted_file
        file = db.get(FileAsset, UUID(action.arguments['file_id']))
        permitted_file(db, run.org_id, run.owner_id, run.request, file, expected_entry=action.arguments.get('_workspace_entry_id'))
    if action.name == 'record_material_note':
        from app.modules.agents.material_memory import validate_entries
        validate_entries(db, run, [action.arguments['_material_note']])
    if action.name == 'write_document_section' or action.kind == 'reflect':
        from app.modules.agents.material_memory import attachment_entry, validate_entries
        query = select(TaskAction).where(TaskAction.run_id == run.id, TaskAction.org_id == run.org_id,
            TaskAction.owner_id == run.owner_id, TaskAction.status == 'completed',
            TaskAction.name.in_(['read_file', 'record_material_note']))
        if action.arguments.get('source_action_ids'):
            query = query.where(TaskAction.id.in_([UUID(str(value)) for value in action.arguments['source_action_ids']]))
        materials = [entry for row in db.scalars(query) if (entry := attachment_entry(row)) is not None]
        if materials and 'files:read' not in allowed:
            raise ModelCallError('TASK_ACCESS_REVOKED', '附件读取权限已撤销')
        validate_entries(db, run, materials)
    profile = action.arguments.get('_definition')
    if profile:
        if (('agents:use' if published else 'skills:use') not in allowed
                or profile.get('expert_release') and 'agents:use' not in allowed):
            raise ModelCallError('TASK_ACCESS_REVOKED', '专家技能使用权限已撤销')
        definitions.check_snapshot(db, run.org_id, profile, allowed)
    if skill := action.arguments.get('_skill'):
        check_skill_access(db, run, skill, allowed)
        if action.arguments.get('_auto_skill'):
            from app.modules.skills.discovery import allowed_candidate

            allowed_candidate(db, run, skill, allowed)


def check_skill_access(db, run, skill, allowed):
    if skill.get('release_id'):
        chat_skills.check_snapshot(db, run.org_id, skill, allowed)
        return
    row = db.get(Skill, UUID(skill['id']))
    if ('skills:use' not in allowed or not row or row.org_id != run.org_id or not row.is_enabled or row.deleted_at
            or not (skill_in_expert_scope(row, run.request.get('_expert') or {}) or chat_skills.is_public(db, row))
            or not set(row.required_permissions).issubset(allowed)
            or not set(skill.get('required_permissions', [])).issubset(allowed)):
        raise ModelCallError('TASK_ACCESS_REVOKED', '技能已停用或使用权限已撤销')


# 普通关键词显式使用 AND，避免 arXiv 默认 OR 加日期排序变成无关最新论文列表；原生字段查询保持原义。
def arxiv_query(query):
    query = query.strip()
    if re.search(r'\b(?:all|ti|au|abs|co|jr|cat|rn|id|submittedDate|lastUpdatedDate):', query):
        return query
    terms = re.findall(r'"[^"\n]+"|[()]|[^\s"()]+', query)
    parts = []
    for term in terms:
        if term in {'AND', 'OR', 'ANDNOT', ')'}:
            parts.append(term)
            continue
        if parts and parts[-1] not in {'AND', 'OR', 'ANDNOT', '('}:
            parts.append('AND')
        parts.append('(' if term == '(' else 'all:"' + term.strip('"').replace('\\', '') + '"')
    if not parts or all(part in {'AND', 'OR', 'ANDNOT', '(', ')'} for part in parts):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '检索条件为空，请提供关键词或短语')
    return ' '.join(parts)


# 将连续失败、空结果和重复条目记录为来源健康度；暂停只影响当前运行，不改变全局资料源配置。
def record_search_health(state, arguments, result, error):
    source = arguments.get('source', 'arxiv')
    health = state.setdefault('search_health', {}).setdefault(source, {})
    if health.get('blocked'):
        return  # 即使重放历史动作，本次运行中已暂停的检索仍应保持暂停。
    if error:
        health['failures'] = health.get('failures', 0) + 1
        health['last_code'] = result.get('code', 'TASK_SEARCH_FAILED')
        health['blocked'] = health['failures'] >= 2
        return
    health['failures'] = 0
    health.pop('last_code', None)
    items = result.get('items', [])
    signature = hashlib.sha256(json.dumps(sorted(str(item.get('url') or item.get('title', '')) for item in items)).encode()).hexdigest()
    health['unchanged'] = health.get('unchanged', 0) + 1 if signature == health.get('signature') else 0
    health['empty'] = health.get('empty', 0) + 1 if not items else 0
    health['signature'] = signature
    health['blocked'] = health['unchanged'] >= 2 or health['empty'] >= 2


# 只访问固定公开 HTTPS 检索端点，禁用代理和跳转，限制时间及响应体积。
async def search(values):
    query, source, limit = values['query'], values.get('source', 'arxiv'), values.get('limit', 5)
    endpoints = {
        'arxiv': ('https://export.arxiv.org/api/query', {'search_query': arxiv_query(query) if source == 'arxiv' else '', 'max_results': limit, 'sortBy': 'relevance', 'sortOrder': 'descending'}),
        'crossref': ('https://api.crossref.org/works', {'query': query, 'rows': limit}),
        'wikipedia': ('https://en.wikipedia.org/w/api.php', {'action': 'query', 'list': 'search', 'srsearch': query, 'srlimit': limit, 'format': 'json'}),
        'github': ('https://api.github.com/search/repositories', {'q': query, 'per_page': limit}),
    }
    url, parameters = endpoints[source]
    window = values.get('_date_window')
    if window:
        from app.modules.agents import search_dates
        parameters = search_dates.parameters(source, parameters, window)
    try:
        async with httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False,
                                     headers={'User-Agent': 'HaigongWorkspace/1.0 (research tool)'}) as client:
            async with client.stream('GET', url, params=parameters) as response:
                if response.status_code != 200:
                    raise ModelCallError('TASK_SEARCH_FAILED', f'公开检索服务返回 HTTP {response.status_code}，请更换资料源或稍后重试')
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 1024 * 1024:
                        raise ModelCallError('TASK_SEARCH_TOO_LARGE', '检索结果过大，请缩小范围')
        if source == 'arxiv':
            root = ElementTree.fromstring(data)
            ns = {'a': 'http://www.w3.org/2005/Atom'}
            items = [{'title': row.findtext('a:title', '', ns).strip(), 'url': row.findtext('a:id', '', ns),
                      'published': row.findtext('a:published', '', ns), 'summary': row.findtext('a:summary', '', ns)[:4000]}
                     for row in root.findall('a:entry', ns)]
        else:
            body = json.loads(data)
            if not isinstance(body, dict):
                raise ValueError('Expected a search response object')
            if source == 'crossref':
                works = body.get('message', {}).get('items', [])
                if not isinstance(works, list) or any(not isinstance(row, dict) or
                        not isinstance(row.get('title', []), list) for row in works):
                    raise ValueError('Invalid search entries')
                items = [{'title': (row.get('title') or [''])[0], 'url': row.get('URL', ''),
                          'summary': (row.get('abstract') or '')[:4000], 'published': row.get('published', {})}
                         for row in works]
            elif source == 'github':
                items = [{'title': row['full_name'], 'url': row['html_url'], 'summary': row.get('description'),
                          'stars': row['stargazers_count'], 'updated_at': row['updated_at'],
                          'published': row.get('created_at')} for row in body.get('items', [])]
            else:
                items = [{'title': row['title'], 'url': 'https://en.wikipedia.org/?curid=' + str(row['pageid']),
                          'summary': re.sub('<[^>]+>', '', row.get('snippet', ''))} for row in body.get('query', {}).get('search', [])]
        if source == 'arxiv' and any(item['url'].startswith('http://arxiv.org/api/errors') or item['title'].lower() == 'error' for item in items):
            raise ModelCallError('TASK_SEARCH_QUERY_INVALID', 'arXiv 拒绝了检索表达式，请简化关键词或更换资料源')
        if window:
            items = search_dates.filter_items(items, window)
        return {'source': source, 'query': query, 'query_version': 2, 'effective_query': parameters.get('search_query', query), 'items': items[:limit],
                **({'date_window': window} if window else {}),
                'note': '检索摘要与元数据；不代表已阅读全文或独立核实全部结论' + ('；没有匹配结果，请简化条件或更换资料源' if not items else '')}
    except httpx.TimeoutException:
        raise ModelCallError('TASK_SEARCH_TIMEOUT', '当前资料源连接超时，请更换资料源，勿反复重试同一来源') from None
    except httpx.HTTPStatusError as error:
        raise ModelCallError('TASK_SEARCH_FAILED', f'当前资料源返回 HTTP {error.response.status_code}，请更换资料源') from None
    except httpx.HTTPError:
        raise ModelCallError('TASK_SEARCH_UNAVAILABLE', '当前网络无法连接此资料源，请选择其他来源') from None
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, ElementTree.ParseError):
        raise ModelCallError('TASK_SEARCH_FAILED', '资料源响应格式无效，请更换来源') from None


# 在成员作用域只读取本人文件元数据，结果不会暴露其他成员的文件。
def list_files(snapshot, values=None):
    from sqlalchemy import and_, func, or_
    from app.models.workspaces import WorkspaceEntry
    from app.modules.agents import workspace_scope
    values = values or {}
    org, member = snapshot['org_id'], snapshot['owner_id']
    request = snapshot.get('request', {})
    workspace = workspace_scope.workspace_id(request.get('workspace'))
    offset = (values.get('page', 1) - 1) * 40
    q = values.get('q', '').strip()
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, member)
        if workspace:
            if not db.scalar(select(func.kg_permission('files:read'))):
                raise ModelCallError('TASK_ACCESS_REVOKED', '当前文件读取权限已撤销')
            workspace_scope.active(db, org, member, request['workspace'])
            query = workspace_scope.entries(org, member, workspace).add_columns(FileAsset).outerjoin(
                FileAsset, FileAsset.id == WorkspaceEntry.file_id).where(or_(WorkspaceEntry.file_id.is_(None), and_(
                    FileAsset.org_id == org, FileAsset.owner_id == member, FileAsset.status == 'ready',
                    FileAsset.custodian_kb_id.is_(None), FileAsset.knowledge_dependencies == [],
                    func.kg_file(FileAsset.id, 'doc.download'))))
            parent = values.get('parent_id')
            if parent or not q:
                query = query.where(WorkspaceEntry.parent_id == (UUID(str(parent)) if parent else None))
            if q:
                query = query.where(WorkspaceEntry.name.icontains(q, autoescape=True))
            rows = db.execute(query.order_by(WorkspaceEntry.name_key, WorkspaceEntry.id).offset(offset).limit(41)).all()
            visible = [{'id': str(file.id), 'name': entry.name, 'size_bytes': file.size_bytes,
                        'entry_id': str(entry.id)} for entry, file in rows[:40] if file]
            folders = [{'id': str(entry.id), 'name': entry.name} for entry, file in rows[:40] if file is None]
            explicit = {row['id']: row for row in request.get('attachments', [])}
            if not parent and not offset and explicit:
                seen = {row['id'] for row in visible}
                for file in db.scalars(select(FileAsset).where(FileAsset.id.in_([UUID(k) for k in explicit]),
                        FileAsset.status == 'ready', FileAsset.owner_id == member, FileAsset.org_id == org,
                        FileAsset.custodian_kb_id.is_(None), FileAsset.knowledge_dependencies == [], func.kg_file(FileAsset.id, 'doc.download'))):
                    saved = explicit[str(file.id)]
                    if (str(file.id) not in seen and q.casefold() in file.name.casefold()
                            and file.sha256 == saved['sha256'] and file.size_bytes == saved['size_bytes']):
                        visible.append({'id': str(file.id), 'name': file.name, 'size_bytes': file.size_bytes, 'source': 'attachment'})
            local, more_local = [], False
            if not parent:
                from app.modules.agents.local_workspace_files import listed
                local, more_local = listed(db, org, member, workspace, q, values.get('page', 1))
            return {'files': visible, 'folders': folders, 'has_more': len(rows) > 40 or more_local,
                    **({'local_files': local} if local else {})}
        query = select(FileAsset).where(FileAsset.org_id == org, FileAsset.owner_id == member, FileAsset.in_file_space,
            FileAsset.status == 'ready', FileAsset.custodian_kb_id.is_(None), FileAsset.knowledge_dependencies == [])
        if q:
            query = query.where(FileAsset.name.icontains(q, autoescape=True))
        rows = db.scalars(query.order_by(FileAsset.created_at.desc(), FileAsset.id).offset(offset).limit(40))
        return {'files': [{'id': str(row.id), 'name': row.name, 'size_bytes': row.size_bytes} for row in rows]}


# 文件字节读取在事务外执行，读取前后的授权由 Worker 检查点保护。
def read_file(snapshot, values):
    from app.modules.agents import task_files
    return task_files.read(snapshot, values)


# 固定文件 ID 保证幂等，按租约隔离对象键，过期执行器不能覆盖新产物。
def save_artifact(job, ident, values, fmt='md', document=None, markdown_text=None):
    from app.modules.agents.document_workspace import operation
    from app.modules.agents.execution_diagnostics import artifact_step
    ident = UUID(str(ident))
    with artifact_step('artifact_render'):
        if fmt == 'md':
            content = values['content'].encode('utf-8')
            mime = 'text/markdown; charset=utf-8'
        else:
            # 保存 Markdown 不依赖 PDF 或 DOCX 渲染模块成功加载。
            from app.integrations.document_export import docx_bytes, pdf_bytes
            from app.modules.agents.manuscript.contracts import Manuscript
            if markdown_text is not None:
                from app.modules.agents.document_workspace import markdown_document
                doc = markdown_document(markdown_text, values['name'])
            else:
                doc = Manuscript.model_validate(document)
            content = docx_bytes(doc) if fmt == 'docx' else pdf_bytes(doc)
            mime = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' if fmt == 'docx' else 'application/pdf'
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', values['name']).strip(' .')[:95] or '任务交付'
    if not name.lower().endswith('.' + fmt):
        name += '.' + fmt
    key = f'tasks/{job["org_id"]}/{job["owner_id"]}/{job["run_id"]}/{ident}/{job["lease_token"]}.{fmt}'
    bucket = get_settings().minio_bucket
    with artifact_step('artifact_preflight'), SessionFactory.begin() as db:
        run, _ = operation(db, job, ident)
        existing = db.get(FileAsset, ident)
        if existing:
            if (existing.org_id != job['org_id'] or existing.owner_id != job['owner_id'] or existing.status != 'ready'
                    or existing.custodian_kb_id or existing.knowledge_dependencies != run.request.get('knowledge_dependencies', [])):
                raise ModelCallError('TASK_FILE_UNAVAILABLE', '已保存文件不可用')
            if fmt == 'md' and existing.sha256 != hashlib.sha256(content).hexdigest():
                raise ModelCallError('TASK_DOCUMENT_CHANGED', '已发布正文与恢复检查点不一致')
            return {'file': {'id': str(existing.id), 'name': existing.name, 'size_bytes': existing.size_bytes,
                             'status': existing.status, 'sha256': existing.sha256}}
    try:
        with artifact_step('artifact_upload'):
            object_storage().put_object(bucket, key, io.BytesIO(content), len(content), content_type=mime)
        with artifact_step('artifact_publish'), SessionFactory.begin() as db:
            run, _ = operation(db, job, ident)
            row = FileAsset(id=ident, org_id=run.org_id, owner_id=run.owner_id, name=name, bucket=bucket,
                knowledge_dependencies=run.request.get('knowledge_dependencies', []),
                object_key=key, size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(), content_type=mime, status='ready')
            db.add(row)
            db.flush()
            result = {'file': {'id': str(row.id), 'name': row.name, 'size_bytes': row.size_bytes,
                               'status': 'ready', 'sha256': row.sha256}}
        return result
    except BaseException:
        # 每个租约使用独立对象键；旧执行器清理时不会删除新租约发布的产物。
        try:
            with SessionFactory.begin() as db:
                set_memory_scope(db, job['org_id'], job['owner_id'])
                saved = db.get(FileAsset, ident)
                referenced = saved is not None and saved.object_key == key
            if not referenced:
                object_storage().remove_object(bucket, key)
        except Exception:
            pass  # 无法确认提交结果时保留对象，优先避免误删已发布文件。
        raise


# 使用当前模型独立运行子代理；文稿专家按真实定义执行规划、起草、审校三阶段。
async def delegate(job, snapshot, action):
    from app.modules.agents.loop_model import text_call
    from app.modules.agents.manuscript.pipeline import generate
    from app.modules.agents.manuscript.contracts import Manuscript
    from app.modules.agents.manuscript.contracts import markdown
    from app.services import task_runs as runs
    args = action['arguments']
    if action['name'] in {'research', 'reviewer'} and not args.get('_definition'):
        instruction = '你是资料分析子代理。梳理证据、比较方法、给出来源与缺口。' if action['name'] == 'research' else '你是独立审阅子代理。只对原要求中的事实缺口和遗漏提出建议，不新增验收门槛。最多列5条问题，800字以内，不复述报告全文。'
        if action['name'] == 'reviewer':
            return await text_call(snapshot, instruction, args['task'], args.get('context', ''), output_tokens=1800, max_characters=6000)
        return await text_call(snapshot, instruction, args['task'], args.get('context', ''), output_tokens=4096, max_characters=18000)
    profile = args['_definition']
    if profile.get('executor_key') == 'workbuddy':
        from app.modules.workbuddy.runtime import child_instructions
        await asyncio.to_thread(runs.progress, job, f'角色委派：{profile["name"]}', 'delegating')
        result = await text_call(snapshot, child_instructions(profile), args['task'], args.get('context', ''),
                                 output_tokens=4096, max_characters=18000)
        return {**result, 'agent': profile['name'], 'agent_key': profile['key'],
                **({'member_release_id': profile['expert_release']['release_id']} if 'expert_release' in profile else {}),
                'definition_version': profile['version'], 'package_sha256': profile.get('package', {}).get('sha256'),
                'execution_mode': 'bounded_role_delegation'}
    brief = {'title': args['title'], 'requirements': args['task'], 'kind': 'report', 'audience': '相关工作负责人',
             'tone': 'formal', 'target_length': args['target_length'], 'reference_text': args.get('context', '')}
    checkpoints = {key: value for key, value in action['result'].items() if key in {'outline', 'draft', 'review'}}
    for stage, key in [('planning', 'outline'), ('drafting', 'draft'), ('reviewing', 'review')]:
        if key not in checkpoints:
            await asyncio.to_thread(runs.progress, job, f'子 Agent {profile["name"]}：{stage}', 'delegating')
            value, _ = await generate(stage, snapshot['connection'], snapshot['window'], brief,
                checkpoints.get('outline'), checkpoints.get('draft'), definition=profile)
            await asyncio.to_thread(runs.child_checkpoint, job, action['id'], key, value)
            checkpoints[key] = value
    document = checkpoints['review']['document']
    return {**checkpoints, 'document': document, 'content': markdown(Manuscript.model_validate(document)), 'agent': profile['name']}


# 仅在本运行和当前授权下匹配成功的同来源同参数检索，命中时返回原动作标识以保留来源链。
def cached_search(job, arguments):
    from app.modules.agents.research_budget import allowed_tool, query_key
    from app.services.task_runs import locked
    with SessionFactory.begin() as db:
        run, _, _ = locked(db, job)
        if not allowed_tool(run.state, 'web_search'):
            raise ModelCallError('TASK_RESEARCH_LIMIT', '检索阶段已结束，请使用已保存资料形成文稿或明确缺口')
        key = query_key(arguments)
        for previous in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
                TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
                TaskAction.kind == 'tool', TaskAction.name == 'web_search',
                TaskAction.status == 'completed').order_by(TaskAction.position)):
            if query_key(previous.arguments) == key:
                # 旧版 arXiv 宽泛 OR 查询结果不能作为当前检索证据复用。
                if arguments.get('source', 'arxiv') == 'arxiv' and previous.result.get('query_version', 1) < 2:
                    continue
                return {**previous.result, 'cache_hit': True, 'cached_action_id': str(previous.id)}
    return None


# 从冻结的技能记录中选出允许展示的标识、版本和资源摘要作为工具观察。
def loaded_skill_observation(saved):
    return {'skill': chat_skills.public_snapshot(saved),
            'loaded': True, 'base_path': saved.get('base_path', ''),
            'resource_paths': [item['path'] for item in saved.get('resource_index', [])] or sorted(saved.get('resources', {}))[:200],
            'note': '完整规程已加入后续模型的loaded_skill_methods；参考文件请按需读取。'}


# 按白名单选择真实实现；不能由模型名称映射到任意 Python 函数。
async def execute(job, snapshot, action):
    if not action.get('id') or not job.get('run_id'):
        raise ModelCallError('TASK_ACTION_CHANGED', '工具执行缺少有效运行与动作检查点')
    from app.services import connector_tasks
    if action['kind'] == 'tool' and action['name'] in {'lark_cli', 'lark_reference'}:
        from app.services import lark_tasks
        return await asyncio.to_thread(lark_tasks.execute, job, action['id'])
    if action['kind'] == 'tool' and action['name'] in connector_tasks.TOOLS:
        return await asyncio.to_thread(connector_tasks.execute, job, action['id'])
    from app.modules.agents.document_workspace import operation
    # 在独立短事务中复核本次动作与租约，防止外部操作继续使用失效授权。
    def verify():
        with SessionFactory.begin() as db:
            operation(db, job, action['id'])
    await asyncio.to_thread(verify)
    from app.modules.agents import loop_model
    args, name = action['arguments'], action['name']
    if action['kind'] == 'tool' and name == team_runs.TOOL:
        return await team_runs.execute(job, snapshot, action)
    if action['kind'] == 'reflect':
        if snapshot.get('research_coverage') and (snapshot['request'].get('_expert') or {}).get('research_code') in {'T01', 'T02', 'T03'}:
            from app.modules.agents.research_review import team_activity
            activity = await asyncio.to_thread(team_activity, job, action['id'])
            snapshot = {**snapshot, 'research_coverage': {**snapshot['research_coverage'], **activity}}
        if args.get('candidate_file_id'):
            from app.modules.agents.document_workspace import reflect_file
            return await reflect_file(job, snapshot, action)
        return await loop_model.reflect(snapshot, args['candidate'])
    if action['kind'] == 'delegate':
        return await delegate(job, snapshot, action)
    if name == 'read_knowledge_excerpt':
        from app.services.evidence_handoffs import read_excerpt
        # 定位已批准的交接来源，复核访问并读回限定引文，使工具仅处理选定范围。
        def read_selected():
            with SessionFactory.begin() as db:
                run, _ = operation(db, job, action['id'])
                source = read_excerpt(db, run.org_id, run.request['handoff']['refs'][args['number'] - 1])
                return {key: value for key, value in source.items() if key != 'excerpt'}
        return await asyncio.to_thread(read_selected)
    if name == 'research_rate':
        return research_rate.RateInput.model_validate({k: v for k, v in args.items()
                                                       if k not in {'summary', 'task_id'}}).calculate()
    if name in project_checks.MANAGED_TOOLS:
        return TOOL_SCHEMAS[name].model_validate({k: v for k, v in args.items()
                                                  if k not in {'summary', 'task_id'}}).calculate()
    if name == 'record_material_note':
        return {'material_note': args['_material_note'], 'summary': '已保存原文引用与待核实解读'}
    if name == 'web_search':
        cached = await asyncio.to_thread(cached_search, job, args)
        if cached is not None:
            return cached
        return await search(args)
    if name == 'list_files':
        return await asyncio.to_thread(list_files, snapshot, args)
    if name == 'read_file':
        if args.get('local_node_id'):
            pinned = action['result'].get('_local_input')
            if not pinned:
                raise ModelCallError('TASK_FILE_UNAVAILABLE', '所选版本尚未从设备同步')
            result = await asyncio.to_thread(read_file, snapshot, {**args, **pinned, '_frozen_local_sha256': args['sha256']})
            if result['sha256'] != args['sha256']:
                raise ModelCallError('TASK_FILE_UNAVAILABLE', '本地材料版本已改变，请重新查看项目文件')
            return result
        return await asyncio.to_thread(read_file, snapshot, args)
    if name == 'save_markdown':
        return await asyncio.to_thread(save_artifact, job, action['id'], args)
    if name in {'write_document_section', 'assemble_document'}:
        from app.modules.agents import document_workspace
        return await getattr(document_workspace, name)(job, snapshot, action)
    if name == 'execute_skill':
        result = await loop_model.text_call(snapshot, args['_skill']['instructions'], args['task'], args.get('context', ''))
        return {**result, 'skill': chat_skills.public_snapshot(args['_skill'])}
    if name == 'csv_statistics':
        from app.modules.agents.sandbox_execution import execute as run_sandbox

        return await run_sandbox(job, action)
    if name == 'load_skill':
        return loaded_skill_observation(args['_skill'])
    if name == 'read_package_resource':
        if args.get('_versioned_resource'):
            from app.services.skill_releases import resource

            def read_released():
                with SessionFactory.begin() as db:
                    run, _ = operation(db, job, action['id'])
                    return resource(db, run.org_id, args['_skill'], args['path'])

            return await asyncio.to_thread(read_released)
        return args['_resource']
    if name == 'export_document':
        if args.get('message_id') or args.get('conversation_file_id'):
            from app.modules.agents.document_workspace import operation, read_markdown_object
            with SessionFactory.begin() as db:
                run, _ = operation(db, job, action['id'])
                from app.services.agent_runs import permissions
                source = selected_export_source(db, run, args, permissions(db, run.org_id, run.owner_id))
                if args.get('message_id'):
                    content = source.content
                    name = '会话稿件-' + args['message_id'][:8]
            if args.get('conversation_file_id'):
                content = await asyncio.to_thread(read_markdown_object, source)
                name = source['file']['name'][:-3]
            return await asyncio.to_thread(save_artifact, job, action['id'],
                {'name': name}, args['format'], markdown_text=content)
        if args.get('file_id'):
            from app.modules.agents.document_workspace import export_markdown
            return await export_markdown(job, action)
        with SessionFactory.begin() as db:
            from app.services import task_runs as runs
            run, _, _ = runs.locked(db, job)
            previous = db.scalar(select(TaskAction).where(TaskAction.id == UUID(args.get('action_id') or args['source_action_id']), TaskAction.run_id == run.id,
                TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id, TaskAction.status == 'completed', TaskAction.kind == 'delegate'))
            document = previous.result.get('document') if previous else None
        if not document:
            raise ModelCallError('TASK_DOCUMENT_UNAVAILABLE', '请选择本任务已完成文稿子 Agent 的动作 ID')
        return await asyncio.to_thread(save_artifact, job, action['id'], {'name': document['title']}, args['format'], document)
    raise ModelCallError('TASK_TOOL_UNAVAILABLE', '工具尚未注册')


def selected_export_source(db, run, args, allowed):
    from app.models.entities import Conversation
    from app.modules.agents.turn_capabilities import source_message, source_artifact
    selection = run.request.get('_selection', {})
    if (selection.get('source_message_id') != args.get('message_id') or selection.get('source_file_id') != args.get('conversation_file_id')
            or selection.get('key') != 'export-' + args['format']):
        raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '导出来源已改变')
    conversation = db.get(Conversation, run.conversation_id)
    if args.get('conversation_file_id'):
        meta = source_artifact(db, conversation, UUID(args['conversation_file_id']), allowed)
        if meta['sha256'] != selection.get('source_sha256'):
            raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '稿件已经改变，请重新选择')
        return meta
    source = source_message(db, conversation, UUID(args['message_id']), allowed)
    if hashlib.sha256(source.content.encode()).hexdigest() != selection.get('source_sha256'):
        raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '原回复已经改变，请重新选择')
    return source
