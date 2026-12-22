"""提供 Agent 和 Skill 定义的查询、编辑与归档接口，并检查内置管理员身份。"""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from app.api.deps import CTX, DB
from app.core.errors import fail
from app.models.capability_packages import CapabilityPackage
from app.models.catalog import Agent, ExpertRelease, Skill, SkillRelease
from app.modules.agents.bundled_experts import Bundle
from app.modules.skills import controlled_search
from app.schemas_catalog import AgentIn, AgentPatch, SkillIn, SkillPatch, SkillReleasePreview, SkillReleasePublish
from app.services.chat_skills import public_scope
from app.services import definition_catalog as definitions
from app.services import expert_releases as releases
from app.services import agent_content, catalog_folders, research_experts, skill_releases
from app.services.audit import audit

router = APIRouter(prefix='/admin', tags=['智能体与 Skill 管理'])


class ResearchChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: research_experts.Scope
    expected_digest: str = Field(pattern=r'^[0-9a-f]{64}$')


@router.get('/research-experts/preview')
def preview_research_experts(response: Response, db: DB, ctx: CTX, scope: research_experts.Scope = 'pilot'):
    response.headers['Cache-Control'] = 'no-store'
    return research_experts.preview(db, ctx, scope)


@router.post('/research-experts/drafts')
def create_research_drafts(body: ResearchChange, request: Request, db: DB, ctx: CTX):
    return research_experts.apply(db, ctx, request, body.scope, body.expected_digest)


@router.post('/research-experts/publish')
def publish_research_experts(body: ResearchChange, request: Request, db: DB, ctx: CTX):
    return research_experts.apply(db, ctx, request, body.scope, body.expected_digest, publish=True)


class FolderPublish(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_digest: str = Field(pattern=r'^[0-9a-f]{64}$')


@router.get('/expert-bundles/{bundle}/preview')
def preview_bundle(bundle: Bundle, response: Response, db: DB, ctx: CTX):
    response.headers['Cache-Control'] = 'no-store'
    return catalog_folders.preview(db, ctx, bundle=bundle)


@router.post('/expert-bundles/{bundle}/publish')
def publish_bundle(bundle: Bundle, body: FolderPublish, request: Request, db: DB, ctx: CTX):
    return catalog_folders.publish(db, ctx, request, body.expected_digest, bundle=bundle)


@router.get('/catalog-folders/preview')
def preview_folders(response: Response, db: DB, ctx: CTX):
    response.headers['Cache-Control'] = 'no-store'
    return catalog_folders.preview(db, ctx)


@router.post('/catalog-folders/publish')
def publish_folders(body: FolderPublish, request: Request, db: DB, ctx: CTX):
    return catalog_folders.publish(db, ctx, request, body.expected_digest)


# 要求内置管理员身份，按组织、搜索和分页条件查询管理目录。
def listing(db, ctx, model, kind, page, page_size, q):
    definitions.require_admin(db, ctx, kind)
    query = select(model).where(model.org_id == ctx.org_id, model.deleted_at.is_(None))
    if model is Skill:
        query = query.where(public_scope())
    if q:
        escaped = q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        query = query.where(or_(model.name.ilike(f'%{escaped}%', escape='\\'), model.key.ilike(f'%{escaped}%', escape='\\')))
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(model.created_at.desc(), model.id).offset((page-1)*page_size).limit(page_size))
    result = [definitions.public(db, row) for row in items]
    if model is Agent and 'skills:manage' in ctx.permissions and any(item['package_id'] for item in result):
        from app.services.zip_folders import editor_ids
        managed = editor_ids(db, ctx.org_id, [row['id'] for row in result])
        for item in result:
            if item['id'] in managed:
                item['zip_editor'] = True
    return {'items': result, 'total': count, 'page': page, 'page_size': page_size}


# 统一处理定义新增或更新，权限和预期版本校验交给目录服务。
def save(db, ctx, request, model, kind, body, ident=None):
    definitions.require_admin(db, ctx, kind)
    row = definitions.save(db, ctx, model, body, ident)
    audit(db, ctx, request, f'{kind}.definition.' + ('updated' if ident else 'created'), kind[:-1], row.id,
        {'key': row.key, 'version': row.version, 'fields': sorted(body.model_fields_set - {'expected_version'})})
    return definitions.public(db, row)


# 软归档定义并写入审计，不物理删除已有运行所引用的记录。
def archive(db, ctx, request, model, kind, ident, version):
    definitions.require_admin(db, ctx, kind)
    row = definitions.archive(db, ctx, model, ident, version)
    audit(db, ctx, request, f'{kind}.definition.archived', kind[:-1], row.id, {'key': row.key, 'version': row.version})
    return {'id': row.id, 'archived': True, 'version': row.version}


# 提供专家定义的管理列表，复用统一的组织与管理员检查。
@router.get('/agents')
def list_agents(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), q: str = Query('', max_length=100)):
    return listing(db, ctx, Agent, 'agents', page, page_size, q)


# 创建专家定义；执行器标识只能选择代码已注册的实现。
@router.post('/agents', status_code=201)
def create_agent(body: AgentIn, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Agent, 'agents', body)


# 读取本组织单个专家的可编辑定义，调用前验证管理员身份。
@router.get('/agents/{ident}')
def agent(ident: UUID, db: DB, ctx: CTX):
    definitions.require_admin(db, ctx, 'agents')
    return definitions.public(db, definitions.own(db, Agent, ctx.org_id, ident))


# 按预期版本更新专家定义，防止管理员相互覆盖修改。
@router.patch('/agents/{ident}')
def update_agent(ident: UUID, body: AgentPatch, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Agent, 'agents', body, ident)


@router.get('/agents/{ident}/content')
def read_content(ident: UUID, response: Response, db: DB, ctx: CTX):
    response.headers['Cache-Control'] = 'no-store'
    return agent_content.read(db, ctx, ident)


@router.post('/agents/{ident}/content/preview')
def preview_content(ident: UUID, body: agent_content.ContentEdit, response: Response, db: DB, ctx: CTX):
    response.headers['Cache-Control'] = 'no-store'
    return agent_content.revise(db, ctx, ident, body)


@router.patch('/agents/{ident}/content')
def save_content(ident: UUID, body: agent_content.ContentSave, request: Request, db: DB, ctx: CTX):
    return agent_content.revise(db, ctx, ident, body, request)


# 软归档指定专家，保留定义和历史执行的可追溯性。
@router.delete('/agents/{ident}')
def delete_agent(ident: UUID, request: Request, db: DB, ctx: CTX, expected_version: int = Query(..., ge=1)):
    return archive(db, ctx, request, Agent, 'agents', ident, expected_version)


class ReleasePreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)
    tool_keys: list[str] | None = Field(default=None, max_length=32)
    member_release_ids: list[UUID] = Field(default_factory=list, max_length=6)
    team_execution: Literal['sequential', 'parallel'] = 'sequential'


class ReleasePublish(ReleasePreview):
    client_request_id: UUID
    expected_dependency_digest: str = Field(pattern=r'^[0-9a-f]{64}$')


class ReleaseActivation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_current_release_id: UUID | None


class ReleaseRevocation(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=500, pattern=r'^[^\x00]+$')


@router.get('/agents/{ident}/releases')
def list_releases(ident: UUID, db: DB, ctx: CTX, page: int = Query(1, ge=1, le=1000)):
    definitions.require_admin(db, ctx, 'agents')
    row = definitions.own(db, Agent, ctx.org_id, ident)
    versions = db.scalars(select(ExpertRelease).where(ExpertRelease.org_id == ctx.org_id,
        ExpertRelease.agent_id == row.id).order_by(ExpertRelease.release_no.desc()).offset((page - 1) * 20).limit(20))
    items = [releases.history_item(version, row) for version in versions]
    current = next((item for item in items if item['is_current']), None)
    if row.published_release_id and not current:
        current = releases.history_item(releases.own(db, row, row.published_release_id), row)
    return {'items': items, 'current_release': current, 'current_release_id': row.published_release_id,
            'publish_block_reason': releases.publish_block_reason(db, row)}


@router.post('/agents/{ident}/releases/preview')
def preview_release(ident: UUID, body: ReleasePreview, db: DB, ctx: CTX):
    from app.modules.agents.loop_tools import TOOL_DESCRIPTIONS
    from app.modules.agents.project_checks import MANAGED_TOOLS
    definitions.require_admin(db, ctx, 'agents')
    row = definitions.own(db, Agent, ctx.org_id, ident)
    releases.require_manual_release(db, row)
    snapshot = releases.draft(db, row, body.expected_version, body.tool_keys,
                              member_release_ids=body.member_release_ids, team_execution=body.team_execution)
    profile = snapshot['profile']
    from app.services.integration_access import expert_options
    external = {} if snapshot['card']['expert_type'] == 'team' else expert_options(db, ctx.org_id)
    return {'expected_dependency_digest': releases.digest(snapshot), 'tool_keys': profile['tool_keys'],
            'tool_options': [{'key': key, 'description': description} for key, description in {**TOOL_DESCRIPTIONS, **external}.items()
                              if key not in {'delegate_team', 'research_rate', *MANAGED_TOOLS}],
            'skills': [{k: skill[k] for k in ('key', 'name', 'version')} for skill in profile['skills']],
            'expert_type': snapshot['card']['expert_type'], 'source_kind': snapshot['card']['source_kind'],
            'members': snapshot['card']['members'], 'member_release_ids': snapshot['member_release_ids'],
            'team_execution': profile['team_execution'],
            'member_options': [] if row.package_id else releases.member_options(db, row)}


@router.post('/agents/{ident}/releases', status_code=201)
def publish_release(ident: UUID, body: ReleasePublish, request: Request, db: DB, ctx: CTX):
    definitions.require_admin(db, ctx, 'agents')
    releases.lock_agent(db, ctx.org_id, ident)
    row = definitions.own(db, Agent, ctx.org_id, ident, lock=True)
    releases.require_manual_release(db, row)
    release, created = releases.publish(db, row, ctx.member.id, body.expected_version, body.tool_keys, body.client_request_id,
                                        body.expected_dependency_digest, member_release_ids=body.member_release_ids,
                                        team_execution=body.team_execution)
    if created:
        audit(db, ctx, request, 'agents.release.publish', 'agent', row.id, releases.summary(release))
    return releases.history_item(release, row)


@router.post('/agents/{ident}/releases/{release_id}/activate')
def activate_release(ident: UUID, release_id: UUID, body: ReleaseActivation, request: Request, db: DB, ctx: CTX):
    definitions.require_admin(db, ctx, 'agents')
    releases.lock_agent(db, ctx.org_id, ident)
    row = definitions.own(db, Agent, ctx.org_id, ident, lock=True)
    release = releases.own(db, row, release_id)
    previous = row.published_release_id
    releases.activate(row, release, body.expected_current_release_id)
    if previous != row.published_release_id:
        audit(db, ctx, request, 'agents.release.activate', 'agent', row.id, releases.summary(release))
    return releases.history_item(release, row)


@router.post('/agents/{ident}/releases/{release_id}/revoke')
def revoke_release(ident: UUID, release_id: UUID, body: ReleaseRevocation, request: Request, db: DB, ctx: CTX):
    definitions.require_admin(db, ctx, 'agents')
    releases.lock_agent(db, ctx.org_id, ident)
    row = definitions.own(db, Agent, ctx.org_id, ident, lock=True)
    release = releases.own(db, row, release_id)
    if release.revoked_at is None:
        releases.revoke(release, ctx.member.id, body.reason)
        audit(db, ctx, request, 'agents.release.revoke', 'agent', row.id, {**releases.summary(release), 'reason': release.revoke_reason})
    return releases.history_item(release, row)


# 提供技能定义的管理列表，不与普通成员的可用技能目录混用。
@router.get('/skills')
def list_skills(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), q: str = Query('', max_length=100)):
    return listing(db, ctx, Skill, 'skills', page, page_size, q)


# 创建技能指令及能力声明，具体执行能力仍受服务端执行器限制。
@router.post('/skills', status_code=201)
def create_skill(body: SkillIn, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Skill, 'skills', body)


@router.post('/skills/presets/technical-report-evidence-review', status_code=201)
def create_evidence_review_preset(request: Request, db: DB, ctx: CTX):
    from app.modules.skills.presets import TECHNICAL_EVIDENCE_KEY, technical_evidence_review

    definitions.require_admin(db, ctx, 'skills')
    ident = db.scalar(insert(Skill).values(org_id=ctx.org_id, created_by=ctx.member.id,
        **technical_evidence_review()).on_conflict_do_nothing(index_elements=['org_id', 'key']).returning(Skill.id))
    row = db.scalar(select(Skill).where(Skill.org_id == ctx.org_id, Skill.key == TECHNICAL_EVIDENCE_KEY))
    if row.deleted_at or not row.is_builtin:
        from app.core.errors import fail
        fail(409, 'SKILL_PRESET_CONFLICT', '该示例技能标识已被占用')
    if ident:
        audit(db, ctx, request, 'skills.preset.created', 'skill', ident, {'key': TECHNICAL_EVIDENCE_KEY})
    return definitions.public(db, row)


# 查询本组织单个技能的管理详情，返回前验证管理员权限。
@router.get('/skills/{ident}')
def skill(ident: UUID, db: DB, ctx: CTX):
    definitions.require_admin(db, ctx, 'skills')
    return definitions.public(db, definitions.own(db, Skill, ctx.org_id, ident))


# 按预期版本保存技能变更，后续运行加载新的修订。
@router.patch('/skills/{ident}')
def update_skill(ident: UUID, body: SkillPatch, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Skill, 'skills', body, ident)


# 软归档技能，避免破坏历史快照和已有定义关联。
@router.delete('/skills/{ident}')
def delete_skill(ident: UUID, request: Request, db: DB, ctx: CTX, expected_version: int = Query(..., ge=1)):
    return archive(db, ctx, request, Skill, 'skills', ident, expected_version)


@router.post('/skills/{ident}/adapters/controlled-search')
def configure_controlled_search(ident: UUID, body: SkillReleasePreview, request: Request, db: DB, ctx: CTX):
    row = skill_releases.target(db, ctx, ident, lock=True)
    if row.version != body.expected_version:
        fail(409, 'DEFINITION_CHANGED', '技能草稿已修改，请刷新后重新配置')
    package = db.get(CapabilityPackage, row.package_id) if row.package_id else None
    if not controlled_search.matches(package, row):
        fail(422, 'SKILL_ADAPTER_SOURCE_MISMATCH', '此归档版本未通过受控搜索适配审核')
    patch = SkillPatch(expected_version=row.version, **controlled_search.definition())
    row = definitions.save(db, ctx, Skill, patch, ident)
    audit(db, ctx, request, 'skills.adapter.configured', 'skill', ident,
          {'adapter': controlled_search.ADAPTER, 'version': row.version, 'package_sha256': package.sha256})
    return definitions.public(db, row)


class SkillReleaseActivation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_active_release_id: UUID | None


class SkillReleaseRevocation(ReleaseRevocation):
    expected_active_release_id: UUID | None
    replacement_release_id: UUID | None = None


@router.get('/skills/{ident}/releases')
def list_skill_releases(ident: UUID, db: DB, ctx: CTX, page: int = Query(1, ge=1, le=1000)):
    row = skill_releases.target(db, ctx, ident)
    versions = db.scalars(select(SkillRelease).where(SkillRelease.org_id == ctx.org_id,
        SkillRelease.skill_id == ident).order_by(SkillRelease.release_no.desc()).offset((page - 1) * 20).limit(21)).all()
    return {'items': [skill_releases.history_item(item, row) for item in versions[:20]],
            'active_release_id': row.active_release_id, 'draft_version': row.version, 'has_more': len(versions) > 20}


@router.get('/skills/{ident}/releases/{release_id}')
def skill_release_detail(ident: UUID, release_id: UUID, db: DB, ctx: CTX):
    row = skill_releases.target(db, ctx, ident)
    release = skill_releases.own(db, row, release_id)
    return {**skill_releases.history_item(release, row), 'instructions': release.snapshot['instructions']}


@router.post('/skills/{ident}/releases/preview')
def preview_skill_release(ident: UUID, body: SkillReleasePreview, db: DB, ctx: CTX):
    row = skill_releases.target(db, ctx, ident)
    data, checksum = skill_releases.draft(db, row, body.expected_version)
    active = skill_releases.find(db, row, row.active_release_id)
    return {'expected_digest': checksum, 'expected_active_release_id': row.active_release_id,
            'expected_version': row.version, 'instructions': data['instructions'],
            'active_instructions': active.snapshot['instructions'] if active else None,
            'source_version': data.get('source_version'), 'runtime': data.get('runtime'), 'discovery': data.get('discovery')}


@router.post('/skills/{ident}/releases', status_code=201)
def publish_skill_release(ident: UUID, body: SkillReleasePublish, request: Request, db: DB, ctx: CTX):
    row = skill_releases.target(db, ctx, ident, lock=True)
    release, created = skill_releases.publish(db, row, ctx.member.id, body)
    if created:
        audit(db, ctx, request, 'skills.release.publish', 'skill', ident, skill_releases.reference(release))
    return skill_releases.history_item(release, row)


@router.post('/skills/{ident}/releases/{release_id}/activate')
def activate_skill_release(ident: UUID, release_id: UUID, body: SkillReleaseActivation, request: Request, db: DB, ctx: CTX):
    row = skill_releases.target(db, ctx, ident, lock=True)
    release = skill_releases.own(db, row, release_id)
    previous = row.active_release_id
    skill_releases.activate(db, row, release, body.expected_active_release_id)
    if row.active_release_id != previous:
        audit(db, ctx, request, 'skills.release.activate', 'skill', ident, skill_releases.reference(release))
    return skill_releases.history_item(release, row)


@router.post('/skills/{ident}/releases/{release_id}/revoke')
def revoke_skill_release(ident: UUID, release_id: UUID, body: SkillReleaseRevocation, request: Request, db: DB, ctx: CTX):
    row = skill_releases.target(db, ctx, ident, lock=True)
    release = skill_releases.own(db, row, release_id)
    if skill_releases.revoke(db, row, release, body.expected_active_release_id, ctx.member.id,
                             body.reason, body.replacement_release_id):
        audit(db, ctx, request, 'skills.release.revoke', 'skill', ident, skill_releases.reference(release))
    return skill_releases.history_item(release, row)
