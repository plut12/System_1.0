"""Explicitly opted-in, version-pinned method discovery for planning tasks."""
import re
import unicodedata
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from typing import Annotated, Literal

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.catalog import MemberSkillPreference, Skill, SkillRelease

MAX_CANDIDATES = 4
MAX_METHOD_BYTES = 16000
MAX_DEPENDENCIES = 8


class Dependency(BaseModel):
    model_config = ConfigDict(extra='forbid')
    skill_id: UUID
    required: bool = True


class DiscoveryConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['explicit_only', 'suggested'] = 'explicit_only'
    terms: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64)]] = Field(
        default_factory=list, max_length=12)
    dependencies: list[Dependency] = Field(default_factory=list, max_length=MAX_DEPENDENCIES)


class AutoPreference(BaseModel):
    model_config = ConfigDict(extra='forbid')
    auto_enabled: bool


def normalize(text: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split())


def matches(goal: str, term: str) -> bool:
    # CJK phrases may be contiguous. Latin terms require whole-word boundaries.
    return term in goal if any(ord(char) > 127 for char in term) else bool(re.search(r'(?<![a-z0-9_])' + re.escape(term) + r'(?![a-z0-9_])', goal))


def preference(db, ctx, skill_id, enabled=None) -> bool:
    from app.services.chat_skills import catalog_entries

    if enabled is True:
        entry = next(catalog_entries(db, ctx, skill_id), None)
        if not entry or not entry[1] or entry[1].snapshot.get('discovery', {}).get('mode') != 'suggested':
            fail(409, 'SKILL_AUTO_UNAVAILABLE', '此技能的活动版本未开放自动使用')
    key = (ctx.org_id, ctx.member.id, skill_id)
    if enabled is True:
        db.execute(insert(MemberSkillPreference).values(org_id=key[0], member_id=key[1], skill_id=key[2])
                   .on_conflict_do_nothing())
    elif enabled is False:
        db.execute(delete(MemberSkillPreference).where(MemberSkillPreference.org_id == key[0],
            MemberSkillPreference.member_id == key[1], MemberSkillPreference.skill_id == key[2]))
    return db.get(MemberSkillPreference, key) is not None if enabled is None else enabled


def release_config(db, skill, runtime):
    from app.services import chat_skills, skill_releases

    config = DiscoveryConfig.model_validate(skill.discovery_config or {})
    terms = sorted(set(map(normalize, config.terms)))
    if config.mode == 'suggested' and (not terms or runtime or not skill.is_visible or not chat_skills.is_public(db, skill)):
        fail(422, 'SKILL_DISCOVERY_INVALID', '自动发现需要可见的文本技能及至少一个匹配短语')
    if config.mode == 'explicit_only' and terms:
        fail(422, 'SKILL_DISCOVERY_INVALID', '仅手动使用的技能无需配置匹配短语')
    if len({item.skill_id for item in config.dependencies}) != len(config.dependencies):
        fail(422, 'SKILL_DEPENDENCY_INVALID', '依赖技能不能重复')
    pins, unavailable_optional = {}, 0
    for item in config.dependencies:
        if item.skill_id == skill.id:
            fail(422, 'SKILL_DEPENDENCY_CYCLE', '技能不能依赖自身')
        other = db.get(Skill, item.skill_id)
        release = (skill_releases.find(db, other, other.active_release_id) if other and other.org_id == skill.org_id
                   and other.is_enabled and not other.deleted_at and chat_skills.is_public(db, other) else None)
        if not release or release.revoked_at or release.snapshot.get('runtime') or not release.snapshot.get('chat_available'):
            if item.required:
                fail(422, 'SKILL_DEPENDENCY_UNAVAILABLE', '必要依赖需要本组织可用的文本发布版本')
            unavailable_optional += 1
            continue
        entries = [{'skill_id': str(other.id), 'release_id': str(release.id), 'sha256': release.content_sha256,
                    'required': True}, *release.snapshot.get('discovery', {}).get('dependencies', [])]
        for entry in entries:
            if entry['skill_id'] == str(skill.id):
                fail(422, 'SKILL_DEPENDENCY_CYCLE', '技能依赖存在循环')
            previous = pins.get(entry['skill_id'])
            if previous and previous['release_id'] != entry['release_id']:
                fail(422, 'SKILL_DEPENDENCY_INVALID', '依赖图包含同一技能的多个版本')
            pins[entry['skill_id']] = {**entry, 'required': bool(item.required and entry['required'] or previous and previous['required'])}
    if len(pins) > MAX_DEPENDENCIES:
        fail(422, 'SKILL_DEPENDENCY_INVALID', '展开后的方法依赖超过上限')
    result = {'mode': config.mode, 'terms': terms, 'dependencies': list(pins.values()), 'unavailable_optional': unavailable_optional}
    try:
        dependencies(db, skill.org_id, {'discovery': result}, None)
    except ModelCallError as error:
        fail(422, error.code, error.message)
    return result


def dependencies(db, org_id, method, allowed, *, used=None):
    from app.services import chat_skills

    bodies = []
    for pin in method.get('discovery', {}).get('dependencies', []):
        row = db.get(Skill, UUID(pin['skill_id']), populate_existing=True)
        release = db.get(SkillRelease, UUID(pin['release_id']), populate_existing=True)
        if (row and row.org_id == org_id and row.is_enabled and not row.deleted_at and chat_skills.is_public(db, row)
                and release and release.org_id == org_id and release.skill_id == row.id and not release.revoked_at
                and release.content_sha256 == pin['sha256'] and (allowed is None or
                {'skills:use', *chat_skills.permissions(row, release)} <= allowed)):
            bodies.append(f"[{release.snapshot['name']}]\n{release.snapshot['instructions']}")
            if used is not None:
                used.append(pin['release_id'])
        elif pin['required'] or pin['release_id'] in method.get('_dependencies_used', []):
            raise ModelCallError('SKILL_DEPENDENCY_UNAVAILABLE', '技能依赖的发布版本、权限或可用状态已变化')
    text = '\n\n'.join(bodies)
    if len(text.encode()) > MAX_METHOD_BYTES:
        raise ModelCallError('SKILL_DEPENDENCY_BUDGET', '技能依赖正文超过上下文预算')
    return text


def materialize(db, org_id, method, allowed):
    if not method.get('discovery', {}).get('dependencies'):
        return method
    used = []
    extra = dependencies(db, org_id, method, allowed, used=used)
    return {**method, '_dependencies_used': used,
            'instructions': method['instructions'] + ('\n\n已固定版本的配套方法\n' + extra if extra else '')}


def freeze(db, ctx, goal: str) -> list[dict]:
    from app.services import chat_skills, skill_releases
    from app.services.execution_policy import org_policy

    if 'skills:use' not in ctx.permissions or not org_policy(db, ctx.org_id)[1].allow_skill_discovery:
        return []
    prefs = set(db.scalars(select(MemberSkillPreference.skill_id).where(MemberSkillPreference.org_id == ctx.org_id,
        MemberSkillPreference.member_id == ctx.member.id)))
    if not prefs:
        return []
    goal = normalize(goal[:6000])
    ranked = []
    for row, release in chat_skills.catalog_entries(db, ctx, skill_ids=prefs):
        if not release:
            continue
        config = release.snapshot.get('discovery', {})
        if config.get('mode') != 'suggested':
            continue
        hits = [term for term in config['terms'] if matches(goal, term)]
        if hits:
            try:
                saved = skill_releases.snapshot(release)
                dependencies(db, ctx.org_id, saved, ctx.permissions)
                size = len(saved['instructions'].encode()) + len(dependencies(db, ctx.org_id, saved, None).encode())
            except ModelCallError:
                continue
            ranked.append((len(hits), max(map(len, hits)), row.key, size, saved))
    ranked.sort(key=lambda row: (-row[0], -row[1], row[2]))
    snapshots, size = [], 0
    for _, _, _, amount, saved in ranked:
        if len(snapshots) == MAX_CANDIDATES:
            break
        if size + amount <= MAX_METHOD_BYTES:
            snapshots.append(saved)
            size += amount
    return snapshots


def allowed_candidate(db, run, saved, allowed):
    from app.services.chat_skills import check_snapshot
    from app.services.execution_policy import org_policy

    current = db.get(MemberSkillPreference, (run.org_id, run.owner_id, UUID(saved['id'])), populate_existing=True)
    row = db.get(Skill, UUID(saved['id']), populate_existing=True)
    if (not current or not row or not row.is_visible or saved.get('discovery', {}).get('mode') != 'suggested'
            or not org_policy(db, run.org_id)[1].allow_skill_discovery):
        raise ModelCallError('SKILL_AUTO_UNAVAILABLE', '本任务的自动技能授权已取消')
    check_snapshot(db, run.org_id, saved, allowed)
