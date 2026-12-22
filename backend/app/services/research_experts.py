"""组织级科研专家试配。仅接受服务端已核定的模板，不从工作目录或请求载入指令。"""
import json
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.errors import fail
from app.models.catalog import Agent, Skill
from app.models.entities import AuditLog, Organization
from app.modules.agents.bundled_experts import CORE_TEMPLATE as TEMPLATE, ENTRIES
from app.modules.agents.registry import SKILL_SEEDS
from app.modules.agents.research_coverage import EXPERT_CODES
from app.modules.skills.presets import TECHNICAL_EVIDENCE_KEY, technical_evidence_review
from app.modules.skills.runtime import ROOT
from app.schemas_catalog import AgentIn, AgentPatch, SkillIn, SkillPatch, SkillReleasePublish
from app.services import catalog_folders, chat_skills, definition_catalog as definitions
from app.services import expert_releases, skill_releases
from app.services.audit import audit
from app.services.authorization import fresh_actor

Scope = Literal['pilot', 'all']
PILOT = {'R04', 'R12'}
CREATED = 'research_experts.draft.created'


@dataclass
class Plan:
    public: dict
    skills: dict[str, Skill]
    agents: dict[str, Agent]
    skill_specs: dict[str, SkillIn]
    agent_specs: dict[str, AgentIn]


def _load(scope):
    catalog = json.loads(TEMPLATE.read_text(encoding='utf-8'))
    roles = [item for item in catalog['agents'] if scope == 'all' or item['code'] in PILOT]
    used = {k for item in roles for k in item['skills']}
    preset = technical_evidence_review()
    builtin = [s for s in SKILL_SEEDS if s['key'] in used]
    methods = [*builtin, *(s for s in catalog['skills'] if s['key'] in used),
               {k: v for k, v in preset.items() if k != 'is_builtin'}]
    skills = {s['key']: SkillIn.model_validate({**s, 'is_enabled': False, 'is_visible': False})
              for s in methods}
    agents = {v['definition']['key']: AgentIn.model_validate(v['definition']) for v in roles}
    if (set(skills) != used or len(skills) != len(methods) or len(roles) != len(agents)
            or any(a.is_enabled or a.is_visible or a.skill_ids for a in agents.values())
            or any(v['code'] != v['guide']['code'] or not v['guide']['choices']
                   or EXPERT_CODES.get(v['definition']['key']) != v['code'] for v in roles)):
        fail(500, 'RESEARCH_TEMPLATE_INVALID', '科研模板的技能依赖或初始状态不正确')
    return catalog, roles, skills, agents


def _rows(db, org, model, keys):
    stmt = select(model).where(model.org_id == org, model.key.in_(list(keys))).execution_options(populate_existing=True)
    return {row.key: row for row in db.scalars(stmt)}


def _matches(row, spec):
    values = spec.model_dump(mode='json', exclude={'is_enabled', 'is_visible', 'skill_ids'})
    if values.get('runtime_config'):
        # 旧版证据预设保存了省略默认值的运行配置。
        from app.modules.skills.contracts_runtime import SkillRuntime
        if not row.runtime_config:
            return False
        try:
            if SkillRuntime.model_validate(row.runtime_config) != spec.runtime_config:
                return False
        except ValueError:
            return False
        values.pop('runtime_config')
    return all(getattr(row, key) == value for key, value in values.items())


def _status(db, row, spec, created, *, tools=None, links=None, guide=None):
    seed = spec.key in {s['key'] for s in SKILL_SEEDS}
    if not row:
        return 'conflict' if seed else 'missing'
    if row.deleted_at or row.package_id:
        return 'conflict'
    if seed:
        if (not row.is_builtin or not row.is_enabled or row.stage != spec.stage or row.tool_names
                or not row.instructions.strip()):
            return 'conflict'
        if not row.uses_releases:
            return 'builtin'
        release = skill_releases.find(db, row, row.active_release_id)
        if (not release or release.revoked_at or release.definition_revision != row.version
                or release.snapshot.get('runtime', {}).get('mode') == 'tool_guided'):
            return 'conflict'
        return 'builtin'
    if row.is_builtin != (spec.key == TECHNICAL_EVIDENCE_KEY) or not _matches(row, spec):
        return 'conflict'
    if isinstance(row, Agent):
        if [s.id for s in definitions.linked(db, row)] != links:
            return 'conflict'
        active = row.published_release_id
    else:
        active = row.active_release_id
    # 未发布同名记录不归本向导接管，即使标题和提示词相同也不例外。
    if not active:
        if not row.is_visible and not row.is_enabled and row.version == 1 and str(row.id) in created:
            return 'draft'
        return 'conflict'
    if not row.is_enabled or not row.is_visible:
        return 'conflict'
    if isinstance(row, Agent):
        release = expert_releases.own(db, row, active)
        profile = release.snapshot['profile']
        if (sorted(tools) != profile['tool_keys'] or release.snapshot['card']['expert_type'] != 'agent'
                or release.snapshot['card'].get('research_guide') != guide
                or [s['id'] for s in profile['skills']] != [str(i) for i in links]):
            return 'conflict'
    else:
        release = skill_releases.find(db, row, active)
    if (not release or release.revoked_at or release.definition_revision != row.version
            or release.snapshot.get('_catalog_folder')):
        return 'conflict'
    return 'published'


def _stamp(row):
    if not row:
        return None
    active = row.published_release_id if isinstance(row, Agent) else row.active_release_id
    return [str(row.id), row.version, str(active), row.is_enabled, row.is_visible]


def _plan(db, ctx, scope: Scope, *, lock=False):
    catalog, roles, skill_specs, agent_specs = _load(scope)
    if lock:
        catalog_folders.lock_definitions(db, ctx.org_id, list(skill_specs), list(agent_specs))
    skills = _rows(db, ctx.org_id, Skill, skill_specs)
    agents = _rows(db, ctx.org_id, Agent, agent_specs)
    ids = [str(r.id) for r in (*skills.values(), *agents.values())]
    created = set(db.scalars(select(AuditLog.resource_id).where(
        AuditLog.org_id == ctx.org_id, AuditLog.action == CREATED, AuditLog.resource_id.in_(ids))))
    organization = db.get(Organization, ctx.org_id)
    info = dict(scope=scope, version=catalog['version'], organization=organization.name,
                skills=[], agents=[], issues=[], blocks=catalog['blocks'])
    # 将种子技能的真实规程和预设资料也纳入复核范围。请求体不接收任何外部资源路径。
    resources, dependencies = {}, {}
    for key, spec in skill_specs.items():
        row = skills.get(key)
        status = _status(db, row, spec, created)
        active = None
        source = spec
        if status == 'builtin':
            source = row
        # 已发布专家必须仍指向当前有效的技能内容。未启用独立发布的写作技能也要比较冻结摘要。
        if status in {'builtin', 'published'}:
            if row.uses_releases:
                active = skill_releases.find(db, row, row.active_release_id)
                dependencies[key] = (str(active.id), active.content_sha256)
            else:
                dependencies[key] = (None, chat_skills.freeze(row)['sha256'])
        if key == TECHNICAL_EVIDENCE_KEY:
            resources[key] = {path: (ROOT / key / path).read_text(encoding='utf-8')
                              for path in spec.runtime_config.resources}
            if status == 'published' and (not active or active.snapshot.get('_resource_bodies') != resources[key]):
                status = 'conflict'
        if status == 'conflict':
            info['issues'].append(f'技能 {key} 已被占用、已变更或不可用，请在技能管理中核对。')
        info['skills'].append(dict(key=key, name=source.name, description=source.description,
                                   instructions=source.instructions, status=status))
    for role in roles:
        spec = agent_specs[role['definition']['key']]
        row = agents.get(spec.key)
        links = [skills[k].id if k in skills else None for k in role['skills']]
        status = _status(db, row, spec, created, tools=role['tool_keys'], links=links, guide=role['guide'])
        if status == 'published':
            release = expert_releases.own(db, row, row.published_release_id)
            frozen = release.snapshot['profile']['skills']
            if any(dependencies.get(k) != (s.get('release_id'), s.get('sha256'))
                   for k, s in zip(role['skills'], frozen, strict=True)):
                status = 'conflict'
        if status == 'conflict':
            info['issues'].append(f'{role["code"]} {spec.name} 的标识、配置或发布版本不匹配，请单独核对。')
        info['agents'].append(dict(code=role['code'], id=str(row.id) if row else None, key=spec.key,
                                   name=spec.name, subtitle=spec.subtitle, description=spec.description,
                                   instructions=spec.instructions, tags=spec.tags, examples=spec.examples,
                                   skills=role['skills'], tool_keys=role['tool_keys'], status=status,
                                   research_guide=role['guide']))
    states = {item['status'] for item in info['skills'] + info['agents']}
    info['can_create'] = not info['issues'] and 'missing' in states
    info['can_publish'] = not info['issues'] and 'missing' not in states and 'draft' in states
    info['digest'] = expert_releases.digest([
        str(ctx.org_id), str(ctx.member.id), organization.execution_policy_revision, info, resources, dependencies,
        [s.model_dump(mode='json') for s in (*skill_specs.values(), *agent_specs.values())],
        [_stamp(skills.get(k)) for k in skill_specs], [_stamp(agents.get(k)) for k in agent_specs]])
    return Plan(info, skills, agents, skill_specs, agent_specs)


def _actor(db, ctx):
    ctx = fresh_actor(db, ctx, 'agents:manage', shared=True)
    definitions.require_admin(db, ctx, 'agents')
    definitions.require_admin(db, ctx, 'skills')
    return ctx


def migration_candidates(db, ctx, *, lock):
    """仅接收本向导实际创建的初始发布。复用旧版对卡片、正文、工具及依赖快照的校验。"""
    plan = _plan(db, ctx, 'all', lock=lock)
    eligible = {a['id']: a['key'] for a in plan.public['agents'] if a['status'] == 'published'
                and plan.agents[a['key']].version == 2}
    created = db.scalars(select(AuditLog.resource_id).where(
        AuditLog.org_id == ctx.org_id, AuditLog.action == CREATED, AuditLog.resource_id.in_(list(eligible))))
    candidates = set()
    for ident in created:
        key = eligible[ident]
        row = plan.agents[key]
        role = next(item for item in plan.public['agents'] if item['key'] == key)
        frozen = expert_releases.own(db, row, row.published_release_id).snapshot['profile']['skills']
        limits = ENTRIES[key].skill_permissions
        if any((set(s['required_permissions']) | set(plan.skills[k].required_permissions)) - set(limits.get(k, []))
               for k, s in zip(role['skills'], frozen, strict=True)):
            continue
        if any(plan.skills[k].instructions != plan.skill_specs[k].instructions
               for k in role['skills'] if k.startswith('manuscript-')):
            continue
        candidates.add(key)
    return candidates, plan.public['digest']


def preview(db, ctx, scope):
    ctx = _actor(db, ctx)
    plan = _plan(db, ctx, scope)
    if not any(row.package_id for row in plan.agents.values()):
        return plan.public
    # 原有场景编辑器按专家 ID 绑定。升级后从实际包读取卡片与私有规程，不再要求公共依赖。
    folder, sources, _, agents = catalog_folders._plan(db, ctx, bundle='core')
    selected = {item['key'] for item in plan.public['agents']}
    if not all(key in agents and (agents[key].origin or {}).get('bundle') == 'core' for key in selected):
        return plan.public
    info = {**plan.public, 'bundled': True, 'version': 'WorkBuddy', 'digest': folder['digest'],
            'can_create': False, 'can_publish': False, 'skills': [], 'agents': [], 'issues': []}
    for item, source in zip(folder['items'], sources):
        if item['key'] not in selected:
            continue
        row = agents[item['key']].row
        ready = item['action'] == 'unchanged'
        if not ready:
            info['issues'].append(f"{row.name} 请在目录同步中核对。{item['reason']}")
        private = []
        for skill in source.plugin.parsed['skills']:
            key = f"{row.key}/{skill['source_name']}"
            private.append(key)
            info['skills'].append(dict(key=key, name=skill['name'], description=skill['description'],
                                      instructions=skill['instructions'], status='published' if ready else 'conflict'))
        info['agents'].append(dict(code=item['research_guide']['code'], id=str(row.id), key=row.key,
                                   name=row.name, subtitle=row.subtitle, description=row.description,
                                   instructions=row.instructions, tags=row.tags, examples=row.examples,
                                   skills=private, tool_keys=item['tool_keys'], research_guide=item['research_guide'],
                                   status='published' if ready else 'conflict'))
    return info


def _create(db, ctx, request, plan):
    def record(row, kind):
        audit(db, ctx, request, CREATED, kind, row.id, {'key': row.key, 'version': row.version})
    for key, spec in plan.skill_specs.items():
        if key in plan.skills:
            continue
        row = definitions.save(db, ctx, Skill, spec)
        if key == TECHNICAL_EVIDENCE_KEY:
            # 内置预设的受控资源只对相应内置技能开放。
            row.is_builtin = True
        plan.skills[key] = row
        record(row, 'skill')
    for item in plan.public['agents']:
        if item['status'] == 'missing':
            links = [plan.skills[key].id for key in item['skills']]
            body = plan.agent_specs[item['key']].model_copy(update={'skill_ids': links})
            record(definitions.save(db, ctx, Agent, body), 'agent')


def _publish(db, ctx, request, plan):
    # 只处理经预览、尚未编辑过的草稿。先冻结依赖，后冻结专家。任何失败由请求事务整体回滚。
    for item in plan.public['skills']:
        if item['status'] != 'draft':
            continue
        row = plan.skills[item['key']]
        body = SkillPatch(expected_version=row.version, is_enabled=True, is_visible=True)
        row = definitions.save(db, ctx, Skill, body, row.id)
        _, digest = skill_releases.draft(db, row, row.version)
        command = SkillReleasePublish(expected_version=row.version, expected_active_release_id=None,
                                      expected_digest=digest, client_request_id=uuid4())
        release, _ = skill_releases.publish(db, row, ctx.member.id, command)
        audit(db, ctx, request, 'skills.release.publish', 'skill', row.id, skill_releases.reference(release))
    for item in plan.public['agents']:
        if item['status'] != 'draft':
            continue
        row = plan.agents[item['key']]
        body = AgentPatch(expected_version=row.version, is_enabled=True, is_visible=True)
        row = definitions.save(db, ctx, Agent, body, row.id)
        tools = item['tool_keys']
        guide = item['research_guide']
        snapshot = expert_releases.draft(db, row, row.version, tools, research_guide=guide)
        release, _ = expert_releases.publish(db, row, ctx.member.id, row.version, tools, uuid4(),
                                             expert_releases.digest(snapshot), research_guide=guide)
        audit(db, ctx, request, 'agents.release.publish', 'agent', row.id, expert_releases.summary(release))


def apply(db, ctx, request, scope, expected_digest, *, publish=False):
    ctx = _actor(db, ctx)
    plan = _plan(db, ctx, scope, lock=True)
    if (expected_digest != plan.public['digest']
            or not plan.public['can_publish' if publish else 'can_create']):
        fail(409, 'RESEARCH_PREVIEW_CHANGED', '科研专家定义或依赖已变化，或存在冲突，请重新预览。')
    try:
        (_publish if publish else _create)(db, ctx, request, plan)
        db.flush()
    except IntegrityError as exc:
        if getattr(exc.orig, 'sqlstate', None) == '23505':
            fail(409, 'RESEARCH_PREVIEW_CHANGED', '有同名记录或新版本刚刚写入，请重新预览。')
        raise
    result = _plan(db, ctx, scope).public
    if result['issues'] or result['can_create'] or result['can_publish'] != (not publish):
        fail(409, 'RESEARCH_PREVIEW_CHANGED', '核对结果与预览不一致，本次变更未生效，请重新预览。')
    return result
