"""Authenticated market browse, suite membership, and administrator import."""
from hashlib import sha256
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert

from app.api.deps import CTX, DB, require
from app.api.capability_library import add_reference
from app.api.catalog_admin import SkillReleasePublish
from app.core.errors import fail
from app.integrations import skillhub
from app.models.skill_market import MemberSkillSuite
from app.services import capability_packages as packages, skill_market as market
from app.services import skill_releases
from app.services.audit import audit

router = APIRouter(prefix='/skills/market', tags=['技能市场'])
Slug = Annotated[str, Path(pattern=skillhub.SLUG)]
SuiteId = Annotated[str, Path(min_length=1, max_length=64)]


class HubVersion(BaseModel):
    version: str = Field(pattern=skillhub.VERSION)


class HubImport(HubVersion):
    expected_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    target_skill_id: UUID | None = None
    expected_version: int | None = Field(None, ge=1)
    install: bool = False


class SuiteState(BaseModel):
    enabled: bool


@router.get('/recommended')
def recommended(db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    return market.recommended(db, ctx)


@router.get('/skillhub')
def hub_listing(db: DB, ctx: CTX, q: str = Query('', max_length=100), category: str = Query('', max_length=80),
                sort: skillhub.Sort = 'score', page: int = Query(1, ge=1), limit: int = Query(24, ge=1, le=100)):
    require(ctx, 'skills:use')
    result = skillhub.listing(q.strip(), category, sort, page, limit)
    local = market.hub_states(db, ctx, [item['slug'] for item in result['items']])
    return {**result, 'items': [item | {'local': local.get(item['slug'])} for item in result['items']]}


@router.get('/skillhub/categories')
def hub_categories(ctx: CTX):
    require(ctx, 'skills:use')
    return {'items': skillhub.categories()}


@router.get('/skillhub/{slug}')
def hub_detail(slug: Slug, db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    return skillhub.detail(slug) | {'local': market.hub_states(db, ctx, [slug]).get(slug)}


def hub_source(slug: str, version: str) -> tuple[dict, str]:
    return {'provider': 'skillhub', 'slug': slug, 'version': version}, 'hub-' + sha256(slug.encode()).hexdigest()[:20]


@router.post('/skillhub/{slug}/preview')
def hub_preview(slug: Slug, body: HubVersion, db: DB, ctx: CTX):
    packages.require_management(db, ctx, skill_only=True)
    source, namespace = hub_source(slug, body.version)
    archive = skillhub.download(slug, body.version)
    existing = packages.source_skill(db, ctx.org_id, '', source)
    target = existing and existing[1].sha256 != sha256(archive).hexdigest()
    result = packages.preview(db, ctx, archive, f'{slug}.zip', namespace,
        target_skill_id=existing[0].id if target else None,
        expected_version=existing[0].version if target else None, market_source=source)
    result['installation_blocker'] = market.source_blocker(result['skills'][0], result['blockers'])
    return result


@router.post('/skillhub/{slug}/import', status_code=201)
def hub_import(slug: Slug, body: HubImport, request: Request, db: DB, ctx: CTX):
    packages.require_management(db, ctx, skill_only=True)
    source, namespace = hub_source(slug, body.version)
    if body.install:
        require(ctx, 'skills:use')
        if body.target_skill_id:
            fail(409, 'SKILLHUB_INSTALL_REVISION', '已有技能的修订须先导入草稿，再从版本管理发布')
    if body.target_skill_id:
        existing = packages.source_skill(db, ctx.org_id, '', source)
        if not existing or existing[0].id != body.target_skill_id or body.expected_version is None:
            fail(409, 'CAPABILITY_UPGRADE_TARGET', '导入目标已变化，请重新预览该技能')
    archive = skillhub.download(slug, body.version)
    result = packages.import_archive(db, ctx, archive, f'{slug}.zip', namespace, body.expected_sha256,
        enable=False, target_skill_id=body.target_skill_id, expected_version=body.expected_version,
        skill_draft=body.target_skill_id is None, market_source=source)
    if body.install:
        ident = UUID(result['skills'][0]['id'])
        skill = skill_releases.target(db, ctx, ident, lock=True)
        if not result['reused']:
            _, digest = skill_releases.draft(db, skill, skill.version)
            release, _ = skill_releases.publish(db, skill, ctx.member.id, SkillReleasePublish(
                expected_version=skill.version, expected_active_release_id=None, expected_digest=digest,
                client_request_id=uuid4()))
            skill.is_enabled = True
            db.flush()
            result['skills'][0]['is_enabled'] = True
            audit(db, ctx, request, 'skills.release.publish', 'skill', ident, skill_releases.reference(release))
        elif not skill.active_release_id or not skill.is_enabled or not skill.is_visible:
            fail(409, 'SKILLHUB_INSTALL_EXISTING', '组织已有此定义，请先在技能管理中处理当前草稿或启停状态')
        add_reference('skills', ident, request, db, ctx)
    audit(db, ctx, request, 'capability.package.imported', 'capability_package', UUID(result['package']['id']),
          {'provider': 'skillhub', 'slug': slug, 'version': body.version, 'sha256': body.expected_sha256,
           'reused': result['reused'], 'install': body.install})
    return result | {'local': market.hub_states(db, ctx, [slug]).get(slug)}


@router.get('/suites')
def suites(db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    installed = market.installed(db, ctx)
    items = []
    for suite in market.suites(db, ctx):
        saved = installed.pop(suite['id'], None)
        items.append(suite | {'available': True, 'installed': saved is not None, 'enabled': bool(saved and saved.enabled)})
    items.extend({'id': row.suite_id, 'name': '已不可用的套件', 'source': '', 'description': '', 'version': None,
                  'skills': [], 'available': False, 'installed': True, 'enabled': row.enabled} for row in installed.values())
    return {'items': items}


@router.post('/suites/{suite_id}')
def add_suite(suite_id: SuiteId, request: Request, db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    if not any(item['id'] == suite_id for item in market.suites(db, ctx)):
        fail(404, 'SKILL_SUITE_UNAVAILABLE', '该套件不存在或有成员技能不可用')
    values = {'org_id': ctx.org_id, 'member_id': ctx.member.id, 'suite_id': suite_id}
    saved = db.scalar(insert(MemberSkillSuite).values(**values).on_conflict_do_nothing().returning(MemberSkillSuite.suite_id))
    if saved:
        audit(db, ctx, request, 'skill_suite.added', 'skill_suite', suite_id)
    return {'enabled': db.get(MemberSkillSuite, (ctx.org_id, ctx.member.id, suite_id)).enabled}


@router.put('/suites/{suite_id}')
def update_suite(suite_id: SuiteId, body: SuiteState, request: Request, db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    if body.enabled and not any(item['id'] == suite_id for item in market.suites(db, ctx)):
        fail(409, 'SKILL_SUITE_UNAVAILABLE', '该套件有成员技能不可用')
    row = db.scalar(update(MemberSkillSuite).where(MemberSkillSuite.org_id == ctx.org_id,
        MemberSkillSuite.member_id == ctx.member.id, MemberSkillSuite.suite_id == suite_id)
        .values(enabled=body.enabled).returning(MemberSkillSuite.suite_id))
    if not row:
        fail(404, 'SKILL_SUITE_NOT_INSTALLED', '请先添加该套件')
    audit(db, ctx, request, 'skill_suite.status_changed', 'skill_suite', suite_id, {'enabled': body.enabled})
    return {'enabled': body.enabled}


@router.delete('/suites/{suite_id}', status_code=204)
def remove_suite(suite_id: SuiteId, request: Request, db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    result = db.execute(delete(MemberSkillSuite).where(MemberSkillSuite.org_id == ctx.org_id,
        MemberSkillSuite.member_id == ctx.member.id, MemberSkillSuite.suite_id == suite_id))
    if result.rowcount:
        audit(db, ctx, request, 'skill_suite.removed', 'skill_suite', suite_id)
