"""Project permitted skills and suites into the marketplace."""
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, load_only, undefer

from app.api.deps import Context
from app.models.capability_packages import CapabilityPackage
from app.models.catalog import CapabilityLibrary, MemberSkillPreference, Skill, SkillRelease
from app.models.skill_market import MemberSkillSuite, SkillMarketMetric
from app.modules.workbuddy.packages import localized
from app.services import chat_skills, definition_catalog, skill_releases


MANUSCRIPT_KEYS = ('manuscript-plan', 'manuscript-draft', 'manuscript-review')
STAGES = {'planning': '提纲规划', 'drafting': '正文起草', 'reviewing': '审校修订', 'custom': '自定义'}


def source_blocker(entry, blockers):
    if blockers:
        return '实现包含尚未接入的必要依赖，请在管理中查看。'
    if not skill_releases.supports_source(entry.get('source_runtime') or {}):
        return '源包声明的工具或执行方式需先配置受支持的运行能力。'
    return None


def hub_states(db, ctx, slugs):
    """Overlay live organization and member state on the independently cached external catalog."""
    if not slugs:
        return {}
    market_source = CapabilityPackage.manifest['_haigong_import']['market_source']
    rows = db.execute(select(Skill, CapabilityPackage.manifest, CapabilityPackage.blockers)
        .options(load_only(Skill.id, Skill.key, Skill.version, Skill.package_id, Skill.source_name,
                           Skill.active_release_id, Skill.is_enabled, Skill.is_visible, Skill.runtime_config))
        .join(CapabilityPackage, CapabilityPackage.id == Skill.package_id)
        .where(Skill.org_id == ctx.org_id, Skill.deleted_at.is_(None), CapabilityPackage.org_id == ctx.org_id,
               CapabilityPackage.kind == 'skill', market_source['provider'].as_string() == 'skillhub',
               market_source['slug'].as_string().in_(slugs)).order_by(Skill.created_at, Skill.id)).all()
    if not rows:
        return {}
    can_manage = 'skills:manage' in ctx.permissions and definition_catalog.is_admin(db, ctx.org_id, ctx.member.id)
    ids = [row.id for row, _, _ in rows]
    added = set(db.scalars(select(CapabilityLibrary.skill_id).where(CapabilityLibrary.org_id == ctx.org_id,
        CapabilityLibrary.owner_id == ctx.member.id, CapabilityLibrary.skill_id.in_(ids))))
    release_ids = [row.active_release_id for row, _, _ in rows if row.active_release_id]
    releases = {row.id: row for row in db.scalars(select(SkillRelease).options(undefer(SkillRelease.snapshot)).where(
        SkillRelease.org_id == ctx.org_id, SkillRelease.id.in_(release_ids), SkillRelease.revoked_at.is_(None)))}
    active_packages = {release.package_id for release in releases.values() if release.package_id}
    active_sources = dict(db.execute(select(CapabilityPackage.id, market_source['version'].as_string())
        .where(CapabilityPackage.org_id == ctx.org_id, CapabilityPackage.id.in_(active_packages))).all())
    result = {}
    for row, manifest, blockers in rows:
        source = manifest['_haigong_import']['market_source']
        release = releases.get(row.active_release_id)
        if release and (release.skill_id != row.id or not chat_skills.permissions(row, release).issubset(ctx.permissions)):
            if not can_manage:
                continue
        if not can_manage and (not row.is_visible or (not release and row.id not in added)):
            continue
        problem = None
        if not release:
            entry = next((item for item in manifest['_haigong_import']['skills'] if item['source_name'] == row.source_name), {})
            problem = source_blocker(entry if not row.runtime_config else {}, blockers)
        status = ('draft' if not release else 'hidden' if not row.is_visible else
                  'disabled' if not row.is_enabled else 'available')
        result.setdefault(source['slug'], {'skill_id': str(row.id), 'key': row.key, 'status': status,
            'added': row.id in added, 'imported_version': source['version'],
            'published_version': (active_sources.get(release.package_id) or release.snapshot.get('source_version')) if release else None,
            'release_no': release.release_no if release else None,
            'has_draft_update': bool(release and release.package_id != row.package_id), 'blocker': problem})
    return result


def count(db: Session, org_id: UUID, skill_id: UUID, metric: Literal['uses', 'additions']) -> None:
    db.execute(insert(SkillMarketMetric).values(org_id=org_id, skill_id=skill_id, **{metric: 1})
        .on_conflict_do_update(index_elements=['org_id', 'skill_id'],
                               set_={metric: getattr(SkillMarketMetric, metric) + 1}))


def recommended(db: Session, ctx: Context) -> dict:
    entries = list(chat_skills.catalog_entries(db, ctx))
    ids = [row.id for row, _ in entries]
    metrics = {row.skill_id: row for row in db.scalars(select(SkillMarketMetric).where(
        SkillMarketMetric.org_id == ctx.org_id, SkillMarketMetric.skill_id.in_(ids)))}
    opted_in = set(db.scalars(select(MemberSkillPreference.skill_id).where(
        MemberSkillPreference.org_id == ctx.org_id, MemberSkillPreference.member_id == ctx.member.id)))
    items = []
    for row, release in entries:
        item = chat_skills.summary(row, release)
        metric = metrics.get(row.id)
        items.append(item | {
            'auto_enabled': row.id in opted_in,
            'category': STAGES[item['stage']],
            'featured': row.is_builtin and row.key in MANUSCRIPT_KEYS and item['chat_available'],
            'use_count': metric.uses if metric else 0,
            'install_count': metric.additions if metric else 0,
            'updated_at': release.created_at if release else row.updated_at,
        })
    items.sort(key=lambda item: (item['featured'], item['use_count'], item['install_count'], item['updated_at']), reverse=True)
    return {'items': items}


def suites(db: Session, ctx: Context) -> list[dict]:
    by_key = {}
    for row, release in chat_skills.catalog_entries(db, ctx):
        summary = chat_skills.summary(row, release)
        item = {key: summary[key] for key in ('id', 'key', 'name', 'chat_available', 'usage_modes')}
        by_key[row.key] = item
    items = []
    if all(key in by_key for key in MANUSCRIPT_KEYS):
        items.append({'id': 'builtin-manuscript', 'name': '文稿工作套件', 'source': '系统预设',
                      'description': '从提纲规划、正文起草到文稿审校。', 'version': None,
                      'skills': [by_key[key] for key in MANUSCRIPT_KEYS]})
    manifest = CapabilityPackage.manifest
    packages = db.execute(select(CapabilityPackage.id, CapabilityPackage.name, CapabilityPackage.version,
        manifest).where(CapabilityPackage.org_id == ctx.org_id, CapabilityPackage.kind == 'skill',
        manifest['_haigong_import']['skills'][1].is_not(None))
        .order_by(CapabilityPackage.name, CapabilityPackage.id))
    for ident, name, version, manifest in packages:
        keys = [item['key'] for item in manifest['_haigong_import']['skills']]
        if not all(key in by_key for key in keys):
            continue
        display = localized(manifest.get('displayName'), name)[:128]
        items.append({'id': f'package-{ident}', 'name': display, 'version': version, 'source': '组织能力包',
                      'description': localized(manifest.get('description'))[:2000],
                      'skills': [by_key[key] for key in keys]})
    return items


def installed(db: Session, ctx: Context) -> dict[str, MemberSkillSuite]:
    return {row.suite_id: row for row in db.scalars(select(MemberSkillSuite).where(
        MemberSkillSuite.org_id == ctx.org_id, MemberSkillSuite.member_id == ctx.member.id))}
