"""管理数据库中的专家和技能目录，检查管理权限、定义关联与运行快照。"""
from datetime import UTC, datetime
from uuid import UUID, uuid4
from pydantic import ValidationError

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import object_session

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.catalog import Agent, AgentSkill, Skill
from app.models.entities import Membership, MembershipRole, Permission, Role, User
from app.modules.agents.manuscript.contracts import VERSION_ID
from app.modules.agents.registry import EXECUTORS, EXECUTOR_SPECS, RETIRED_BUILTIN_AGENT_KEYS, SKILL_SEEDS, stage_label

STAGES = ('planning', 'drafting', 'reviewing')


# 检查成员是否持有组织内置管理员角色，管理定义不只依赖客户端声明。
def is_admin(db, org_id, member_id):
    return bool(db.scalar(select(Role.id).join(MembershipRole,
        (MembershipRole.org_id == Role.org_id) & (MembershipRole.role_id == Role.id)).join(Membership,
        (Membership.id == MembershipRole.membership_id) & (Membership.org_id == Role.org_id)).join(User, User.id == Membership.user_id).where(
        Role.org_id == org_id, Role.code == 'admin', Role.is_builtin, MembershipRole.membership_id == member_id,
        Membership.status == 'active', User.is_active).limit(1)))


# 没有内置管理员身份时统一拒绝定义管理操作。
def require_admin(db, ctx, kind):
    if f'{kind}:manage' not in ctx.permissions or not is_admin(db, ctx.org_id, ctx.member.id):
        fail(403, 'ADMIN_REQUIRED', '仅系统管理员可以管理智能体和 Skill')


# 幂等补齐可独立使用的内置 Skill。
def seed_definitions(db, org_id):
    """仅在显式初始化组织时写入，读取目录时不得隐式创建定义。"""
    for value in SKILL_SEEDS:
        db.execute(insert(Skill).values(id=uuid4(), org_id=org_id, **value, is_enabled=True, is_visible=True, is_builtin=True).on_conflict_do_nothing(index_elements=['org_id', 'key']))


def retired_builtin(row: Agent | None) -> bool:
    return bool(row and row.deleted_at and row.is_builtin and row.key in RETIRED_BUILTIN_AGENT_KEYS)


# 查找本组织未归档定义，可为更新请求取得行锁。
def own(db, model, org, ident, lock=False):
    query = select(model).where(model.org_id == org, model.id == ident, model.deleted_at.is_(None))
    row = db.scalar(query.with_for_update() if lock else query)
    if not row:
        fail(404, 'DEFINITION_NOT_FOUND', '定义不存在或无权访问')
    return row


# 通过组织内稳定 key 解析专家，避免使用前端传入的动态执行路径。
def by_key(db, org, key, enabled=True, *, include_retired=False):
    row = db.scalar(select(Agent).where(Agent.org_id == org, Agent.key == key))
    if row and not enabled and include_retired and retired_builtin(row):
        return row
    if not row or row.deleted_at or (enabled and not row.is_enabled):
        fail(409, 'AGENT_UNAVAILABLE', '智能体已停用或不可用')
    return row


# 按配置位置读取专家关联的 Skill，保持阶段激活顺序稳定。
def linked(db, row):
    return list(db.scalars(select(Skill).join(AgentSkill,
        (AgentSkill.org_id == Skill.org_id) & (AgentSkill.skill_id == Skill.id)).where(
        AgentSkill.org_id == row.org_id, AgentSkill.agent_id == row.id).order_by(AgentSkill.position)))


# 校验定义启用状态和实际执行器是否注册，不把目录展示当作运行就绪。
def executable(row, skills, permissions=None):
    spec = EXECUTOR_SPECS.get(row.executor_key)
    matches = (len(skills) <= 20 and bool(row.instructions.strip()) and package_ready(row)
        and (permissions is None or not skills or 'skills:use' in permissions)) if row.executor_key == 'workbuddy' else spec and (len(skills) == len(spec.skill_keys) and {s.key for s in skills} == set(spec.skill_keys)
        if spec.skill_keys else len(skills) == len(spec.skill_stages) and {s.stage for s in skills} == set(spec.skill_stages))
    return (row.is_enabled and not row.deleted_at and EXECUTORS.get(row.executor_key) == row.executor_version
        and matches
        and all(s.is_enabled and not s.deleted_at and (s.uses_releases or not s.tool_names) for s in skills)
        and (permissions is None or all(s.uses_releases or set(s.required_permissions).issubset(permissions) for s in skills)))


def package_ready(row):
    """已保存的依赖阻断条件仍然生效，仅启用目录项不能绕过该条件。"""
    if not getattr(row, 'package_id', None):
        return True
    from app.models.capability_packages import CapabilityPackage
    db = object_session(row)
    package = db.get(CapabilityPackage, row.package_id) if db else None
    return bool(package and package.org_id == row.org_id and not package.blockers)


# 校验关联技能及权限后冻结专家和技能定义，作为本轮持久运行依据。
def snapshot(db, row, permissions):
    from app.modules.skills.runtime import freeze_runtime
    from app.services import chat_skills, skill_releases
    skills = linked(db, row)
    if not executable(row, skills, permissions):
        fail(409, 'AGENT_SKILL_UNAVAILABLE', '智能体所需 Skill 未启用、未完整配置或当前账号无使用权限')
    profile = {'id': str(row.id), 'key': row.key, 'name': row.name, 'version': row.version,
        'executor_key': row.executor_key, 'executor_version': row.executor_version, 'instructions': row.instructions,
        'skills': []}
    for skill in skills:
        if skill.uses_releases:
            release = skill_releases.find(db, skill, skill.active_release_id)
            if (not release or release.revoked_at
                    or permissions is not None and not chat_skills.permissions(skill, release).issubset(permissions)):
                fail(409, 'AGENT_SKILL_UNAVAILABLE', '专家依赖的技能没有可用发布版本')
            saved = skill_releases.snapshot(release)
            if row.executor_key != 'workbuddy':
                if saved.get('runtime', {}).get('mode') == 'tool_guided' or saved['stage'] != skill.stage:
                    fail(409, 'AGENT_SKILL_UNAVAILABLE', '技能发布版本与文稿阶段不兼容')
                saved['instructions'] = saved.get('definition_instructions', saved['instructions'])
            if permissions is not None:
                from app.modules.skills.discovery import materialize

                try:
                    saved = materialize(db, row.org_id, saved, permissions)
                except ModelCallError as error:
                    fail(409, error.code, error.message)
        elif row.executor_key == 'workbuddy':
            saved = chat_skills.freeze(skill)
        else:
            saved = {key: getattr(skill, key) for key in ('key', 'name', 'stage', 'version', 'instructions', 'required_permissions')}
            saved['id'] = str(skill.id)
        profile['skills'].append(saved)
    if row.executor_key == 'workbuddy':
        from app.services.capability_packages import freeze_agent_package
        profile['package'] = freeze_agent_package(db, row) or {}
    return freeze_runtime(profile)


# 运行期间重新检查快照对应定义是否仍允许使用，及时处理停用或权限撤销。
def check_snapshot(db, org, profile, permissions):
    from uuid import UUID
    row = db.get(Agent, UUID(profile['id']))
    if not row or row.org_id != org or not row.is_enabled or row.deleted_at:
        raise ModelCallError('AGENT_DEFINITION_DISABLED', '智能体已停用或归档')
    if pinned := profile.get('expert_release'):
        from app.services.expert_releases import check_live
        check_live(db, org, row.id, pinned)
    from app.models.capability_packages import CapabilityPackage
    pinned_package_id = (profile.get('package') or {}).get('id') if pinned else None
    pinned_package = db.get(CapabilityPackage, UUID(pinned_package_id)) if pinned_package_id else None
    if profile.get('executor_key') == 'workbuddy' and (
            (pinned_package_id and (not pinned_package or pinned_package.org_id != org or pinned_package.blockers))
            or (not pinned and not package_ready(row))):
        raise ModelCallError('AGENT_DEFINITION_DISABLED', '实现包依赖不可用')
    if profile.get('executor_key') == 'workbuddy' and profile['skills'] and 'skills:use' not in permissions:
        raise ModelCallError('AGENT_SKILL_DISABLED', '关联Skill的使用权限已撤销')
    for saved in profile['skills']:
        if saved.get('release_id'):
            from app.services.chat_skills import check_snapshot as check_skill
            check_skill(db, org, saved, permissions)
            continue
        skill = db.get(Skill, UUID(saved['id']))
        if (not skill or skill.org_id != org or not skill.is_enabled or skill.deleted_at
                or (set(saved['required_permissions']) | set(skill.required_permissions)) - permissions):
            raise ModelCallError('AGENT_SKILL_DISABLED', '关联 Skill 已停用、归档或使用权限已失效')


# 筛选本组织当前可见、启用的专家，转换为成员发现页卡片。
def turn_unavailable_reason(row, permissions):
    if row.executor_key.startswith('academic_'):
        from app.services.agent_runs import NEEDED
        if not NEEDED.issubset(permissions):
            return '学术写作工作区需要专家、技能及文件读写权限'
    if row.executor_key == 'manuscript' and 'skills:use' not in permissions:
        return '文稿专家需要技能使用权限'
    return None


def catalog_package(db, row: Agent, release=None):
    from app.models.capability_packages import CapabilityPackage
    ident = row.package_id
    if release:
        pinned = release.snapshot['profile'].get('package', {}).get('id')
        ident = UUID(pinned) if pinned else None
    if ident:
        package = db.get(CapabilityPackage, ident)
        if package and package.org_id == row.org_id:
            return package
    return None


def catalog(db, ctx, *, agent_key: str | None = None):
    query = select(Agent).where(Agent.org_id == ctx.org_id, Agent.is_visible, Agent.is_enabled, Agent.deleted_at.is_(None))
    if agent_key is not None:
        query = query.where(Agent.key == agent_key)
    rows = db.scalars(query.order_by(Agent.created_at, Agent.id))
    from app.services import capability_packages, chat_skills, expert_releases
    cards = []
    methods = None
    for row in rows:
        release = None
        if row.published_release_id:
            release = expert_releases.own(db, row, row.published_release_id)
            try:
                expert_releases.checked_profile(db, row, release, ctx.permissions)
            except ModelCallError:
                continue
            card = {**release.snapshot['card'], **expert_releases.summary(release)}
        else:
            skills = linked(db, row)
            if not executable(row, skills, ctx.permissions):
                continue
            card = public_card(row)
            card['turn_unavailable_reason'] = turn_unavailable_reason(row, ctx.permissions)
            card['operations'] = []
            if row.executor_key == 'manuscript' and 'skills:use' in ctx.permissions:
                if methods is None:
                    methods = {item['id']: item for item in chat_skills.choices(db, ctx) if item['chat_available']}
                for skill in skills:
                    if method := methods.get(str(skill.id)):
                        stage = method['stage']
                        card['operations'].append({'key': method['key'], 'definition_id': method['id'],
                            'version': method['version'], 'release_id': method.get('release_id'), 'stage': stage,
                            'name': {'reviewing': '审校草稿', 'drafting': '起草正文', 'planning': '规划提纲'}.get(stage, method['name'])})
        if package := catalog_package(db, row, release):
            card.update(expert_type=package.kind, source_kind='package',
                        presentation=capability_packages.catalog_presentation(package, row.source_name, card))
        cards.append(card)
    return cards


# 从专家定义提取发现页显示和召唤所需信息，省略管理指令。
def public_card(row):
    spec = EXECUTOR_SPECS.get(row.executor_key)
    return {'id': row.id, 'key': row.key, 'name': row.name, 'subtitle': row.subtitle, 'description': row.description,
        'version': str(row.version), 'version_id': str(VERSION_ID) if row.key == 'manuscript' else str(row.id),
        'category': row.category, 'icon': row.icon, 'tags': row.tags, 'abilities': row.abilities, 'examples': row.examples,
        'executor_key': row.executor_key, 'workspace_path': spec.workspace_path if spec else None,
        'steps': [{'key': s, 'label': stage_label(s)} for s in (spec.stages if spec else ())]}


# 生成定义管理详情，按需附带有序技能引用及当前修订信息。
def public(db, row):
    data = {c.name: getattr(row, c.name) for c in row.__table__.columns}
    if isinstance(row, Agent):
        skills = linked(db, row)
        data.update(skill_ids=[s.id for s in skills], skills=[{
            'id': s.id, 'key': s.key, 'name': s.name, 'stage': s.stage, 'is_enabled': s.is_enabled,
            'is_visible': s.is_visible, 'is_private': bool(row.package_id and s.package_id == row.package_id),
        } for s in skills], runnable=executable(row, skills))
    elif row.package_id and row.source_name == 'multi-search-engine':
        from app.models.capability_packages import CapabilityPackage
        from app.modules.skills.controlled_search import matches

        data['controlled_search_available'] = matches(db.get(CapabilityPackage, row.package_id), row)
    return data


# 校验技能关联的组织、存在性与阶段要求，加锁后保存有序关系。
def validate_links(db, ctx, agent, values):
    from app.services.chat_skills import is_public
    skill_ids = values['skill_ids']
    if len(skill_ids) != len(set(skill_ids)):
        fail(422, 'INVALID_SKILL_LINKS', '不能重复关联同一 Skill')
    found = list(db.scalars(select(Skill).where(Skill.org_id == ctx.org_id, Skill.id.in_(skill_ids), Skill.deleted_at.is_(None)).order_by(Skill.id).with_for_update(read=True)))
    if len(found) != len(skill_ids):
        fail(404, 'DEFINITION_NOT_FOUND', '关联 Skill 不存在或不属于本组织')
    if any(s.package_id != agent.package_id and not is_public(db, s) for s in found):
        fail(422, 'SKILL_PACKAGE_SCOPE', '专家包内 Skill 仅可关联同包专家')
    spec = EXECUTOR_SPECS.get(values['executor_key'])
    valid = len(found) <= 20 if values['executor_key'] == 'workbuddy' else spec and (len(found) == len(spec.skill_keys) and {s.key for s in found} == set(spec.skill_keys)
        if spec.skill_keys else len(found) == len(spec.skill_stages) and {s.stage for s in found} == set(spec.skill_stages))
    if values['is_enabled'] and (not valid or any(not s.is_enabled or s.tool_names for s in found)):
        fail(422, 'INVALID_SKILL_LINKS', '启用前需关联该执行器要求的全部已启用且无外部工具的 Skill')
    by_id = {skill.id: skill for skill in found}
    return [by_id[ident] for ident in skill_ids]


def check_role_preloads(roles, linked_names, enabled):
    preloads = {a['source_name']: list(dict.fromkeys(a['preload_skills']))
                for a in roles if enabled and a.get('preload_skills')}
    if any(set(names) - linked_names for names in preloads.values()):
        fail(422, 'AGENT_PRELOAD_MISSING', '角色声明的预载技能未关联，请重新关联、修改文件头的 skills 或关闭按角色预载')
    return preloads


# 确保技能声明的权限码都来自系统目录，拒绝无效或拼写错误的权限。
def validate_permissions(db, values):
    codes = set(values.get('required_permissions', []))
    if codes - set(db.scalars(select(Permission.code).where(Permission.code.in_(codes)))):
        fail(422, 'UNKNOWN_PERMISSION', 'Skill 引用了不存在的权限')


# 按管理员身份和 expected_version 保存定义，递增版本并更新经校验的关联及审计。
def save(db, ctx, model, body, ident=None):
    from app.schemas_catalog import AgentIn, SkillIn
    values = body.model_dump(exclude_unset=True)
    provided = set(values)
    if ident:
        row = own(db, model, ctx.org_id, ident, lock=True)
        if values.pop('expected_version') != row.version:
            fail(409, 'DEFINITION_CHANGED', '定义已被修改，请刷新后再编辑')
        if 'key' in values and values['key'] != row.key:
            fail(422, 'IMMUTABLE_KEY', '定义标识创建后不可修改')
        if model is Skill and row.is_builtin and (values.get('stage', row.stage) != row.stage or values.get('tool_names', row.tool_names)):
            fail(422, 'IMMUTABLE_SKILL_STAGE', '内置 Skill 的阶段和无外部工具约束不可修改')
        if model is Agent and row.is_builtin and (values.get('executor_key', row.executor_key) != row.executor_key
                or values.get('executor_version', row.executor_version) != row.executor_version):
            fail(422, 'IMMUTABLE_EXECUTOR', '内置专家的执行器不可更改，可以创建自定义专家')
        if model is Agent and row.package_id and values.get('executor_key', row.executor_key) != 'workbuddy':
            fail(422, 'IMMUTABLE_EXECUTOR', '导入专家使用原生通用执行器，不能改成固定文稿流程')
        if model is Agent and row.published_release_id and values.get('executor_key', row.executor_key) != row.executor_key:
            fail(422, 'IMMUTABLE_EXECUTOR', '专家已有发布版本，请保留使用的执行流程')
        schema = AgentIn if model is Agent else SkillIn
        original = {key: getattr(row, key) for key in schema.model_fields if key != 'skill_ids'}
        if model is Agent:
            original['skill_ids'] = [s.id for s in linked(db, row)]
        preserved_instructions = row.instructions if row.package_id and 'instructions' not in provided else None
        if preserved_instructions is not None:
            original['instructions'] = ''
        try:
            values = schema.model_validate({**original, **values}).model_dump()
        except ValidationError:
            fail(422, 'INVALID_DEFINITION', '定义输入格式或总长度不正确，请检查字段')
        if preserved_instructions is not None:
            values['instructions'] = preserved_instructions
    else:
        values = body.model_dump()
        row = model(id=uuid4(), org_id=ctx.org_id, created_by=ctx.member.id)
    if values.get('is_enabled') and not (model is Skill and values['uses_releases']) and not package_ready(row):
        fail(422, 'CAPABILITY_DEPENDENCIES_UNSUPPORTED', '实现包有未接入依赖，不能启用')
    if model is Agent:
        if not ident or 'skill_ids' in provided or 'executor_key' in provided or ('is_enabled' in provided and values['is_enabled']):
            skills = validate_links(db, ctx, row, values)
            if row.package_id and 'skill_ids' in provided and (package := catalog_package(db, row)):
                # 单独调整关联时也要保留预载依赖。整包修订则按更新后的角色声明校验。
                meta = package.manifest['_haigong_import']
                private = {s.source_name for s in skills if s.package_id == row.package_id}
                check_role_preloads(meta['agents'], private, meta.get('folder_entry') or meta.get('preload_enabled'))
    else:
        validate_permissions(db, values)
        if values.get('discovery_config'):
            from app.modules.skills.discovery import DiscoveryConfig

            values['discovery_config'] = DiscoveryConfig.model_validate(values['discovery_config']).model_dump(mode='json')
    skill_ids = values.pop('skill_ids', None)
    for key, value in values.items():
        setattr(row, key, value)
    row.updated_by = ctx.member.id
    if ident:
        row.version += 1
    db.add(row)
    db.flush()
    if skill_ids is not None and (not ident or 'skill_ids' in provided):
        db.execute(delete(AgentSkill).where(AgentSkill.org_id == ctx.org_id, AgentSkill.agent_id == row.id))
        db.add_all([AgentSkill(org_id=ctx.org_id, agent_id=row.id, skill_id=s, position=i) for i, s in enumerate(skill_ids)])
        db.flush()
    return row


# 拒绝归档受保护的内置定义，其余定义软归档并保留运行引用。
def archive(db, ctx, model, ident, version):
    row = own(db, model, ctx.org_id, ident, lock=True)
    if row.version != version:
        fail(409, 'DEFINITION_CHANGED', '定义已被修改，请刷新后再归档')
    if row.is_builtin:
        fail(409, 'BUILTIN_DEFINITION', '内置定义不可归档，可通过显示和启用开关管理')
    row.deleted_at, row.is_enabled, row.is_visible = datetime.now(UTC), False, False
    row.version += 1
    row.updated_by = ctx.member.id
    db.flush()
    return row
