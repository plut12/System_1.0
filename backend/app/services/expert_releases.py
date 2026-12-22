"""发布组织通用专家，解析新召唤和既有会话固定的版本。"""
from datetime import UTC, datetime
import hashlib
import json
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select, text

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.catalog import Agent, ExpertRelease, Skill
from app.services import definition_catalog as definitions

CHANGED = '专家发布版本已变化，请重新选择'
REVOKED = '此专家发布版本已撤回，请选择可用版本'
DEFAULT_TOOLS = {'read_file', 'list_files', 'record_material_note', 'save_markdown', 'load_skill', 'read_package_resource'}
MEMBER_METHOD_LIMIT = 24000


def digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def lock_agent(db, org_id: UUID, agent_id: UUID, *, shared=False) -> None:
    # 成员受定义表的写 RLS 限制。使用事务级共享锁与发布管理并发协调。
    function = 'pg_advisory_xact_lock_shared' if shared else 'pg_advisory_xact_lock'
    db.execute(text(f'SELECT {function}(hashtextextended(:key, 0))'),
               {'key': f'expert-release:{org_id}:{agent_id}'})


def publish_block_reason(db, row: Agent) -> str | None:
    """目录按最后一次发布判断归属，切换默认版本后也需保护当前内置版本。"""
    versions = select(ExpertRelease.id, ExpertRelease.snapshot['_catalog_folder']['bundle'].as_string()).where(
        ExpertRelease.org_id == row.org_id, ExpertRelease.agent_id == row.id)
    latest = db.execute(versions.order_by(ExpertRelease.release_no.desc()).limit(1)).first()
    if not latest:
        return None
    latest_id, group = latest
    if not group and row.published_release_id and row.published_release_id != latest_id:
        current = db.execute(versions.where(ExpertRelease.id == row.published_release_id)).first()
        group = current[1] if current else None
    if group:
        from app.modules.agents.bundled_experts import GROUPS
        return f'此专家由内置专家包管理。请在「目录同步」中选择「{GROUPS.get(group, group)}」发布新版，以保留任务表单和工具范围。'
    return None


def require_manual_release(db, row: Agent) -> None:
    """手工发布或导入修订包前检查，避免覆盖内置来源和已绑定的包。"""
    if reason := publish_block_reason(db, row):
        fail(409, 'EXPERT_BUNDLE_MANAGED', reason)


def summary(row: ExpertRelease) -> dict:
    card = row.snapshot['card']
    return {'agent_key': card['key'], 'display_name': card['name'], 'release_id': str(row.id),
            'release_no': row.release_no, 'runtime_kind': 'task', 'expert_type': card['expert_type'],
            'content_sha256': row.content_sha256, 'revoked': row.revoked_at is not None}


def history_item(row: ExpertRelease, agent: Agent) -> dict:
    snapshot = row.snapshot
    return {**summary(row), 'definition_revision': row.definition_revision, 'created_at': row.created_at,
            'revoked_at': row.revoked_at, 'revoke_reason': row.revoke_reason,
            'is_current': row.id == agent.published_release_id, 'tool_keys': snapshot['profile']['tool_keys'],
            'member_release_ids': snapshot.get('member_release_ids', []),
            'team_execution': snapshot['profile'].get('team_execution', 'sequential')}


def team_members(profile: dict) -> list[dict]:
    return profile.get('team_members', profile.get('package', {}).get('agents', []))


def member_profile(root: dict, role: dict) -> dict:
    if role.get('expert_release'):
        return role
    return {key: value for key, value in {**root, **role,
        'package': {**root['package'], 'agent_name': role.get('source_name', role['key'])}}.items()
        if key != 'expert_release'}


def member_options(db, agent: Agent) -> list[dict]:
    rows = db.scalars(select(ExpertRelease).join(Agent,
        (Agent.org_id == ExpertRelease.org_id) & (Agent.id == ExpertRelease.agent_id)).where(
        ExpertRelease.org_id == agent.org_id, ExpertRelease.agent_id != agent.id, ExpertRelease.revoked_at.is_(None),
        Agent.is_visible, Agent.is_enabled, Agent.deleted_at.is_(None)).order_by(Agent.name, ExpertRelease.release_no.desc()))
    return [summary(row) for row in rows if row.snapshot['card']['expert_type'] == 'agent']


def _member_method(db, org_id, saved):
    from app.modules.skills.folder_release import member_text
    from app.services.skill_releases import resource

    text = saved['instructions']
    if saved.get('release_id') and saved.get('package_sha256') and saved.get('resource_index'):
        try:
            text = member_text(text, saved['resource_index'],
                               lambda entry: resource(db, org_id, saved, entry['path'])['content'])
        except ModelCallError:
            fail(409, 'EXPERT_TEAM_METHOD_INVALID', '成员技能资料已不可用，请核对技能发布版本')
    return {'name': saved['name'], 'instructions': text}


def draft(db, agent: Agent, expected_version: int, tool_keys: list[str] | None, *,
          member_release_ids: list[UUID] | None = None, team_execution='sequential', lock=False,
          folder_source: dict | None = None, research_guide: dict | None = None) -> dict:
    from app.modules.agents.loop_tools import TOOL_PERMISSIONS
    if agent.version != expected_version:
        fail(409, 'DEFINITION_CHANGED', '专家定义已修改，请重新预览')
    if agent.executor_key != 'workbuddy' or not agent.is_visible:
        fail(409, 'EXPERT_RELEASE_UNSUPPORTED', '当前只能发布通用专家入口')
    skills = definitions.linked(db, agent)
    if lock and skills:
        db.scalars(select(Skill).where(Skill.org_id == agent.org_id, Skill.id.in_([s.id for s in skills]))
                   .order_by(Skill.id).with_for_update(read=True).execution_options(populate_existing=True)).all()
    profile = definitions.snapshot(db, agent, None)
    if package := profile['package']:
        roles = {role['source_name']: role for role in package['agents'] if role['id'] != profile['id']}
        members = list(dict.fromkeys(package['member_names'])) if package.get('expert_type') == 'team' else []
        if set(members) - roles.keys():
            fail(409, 'EXPERT_TEAM_MEMBER_UNAVAILABLE', '团队声明的成员已停用或不可用')
        package['agents'] = [roles[name] for name in members]
    native_members = []
    if member_release_ids:
        if agent.package_id:
            fail(422, 'EXPERT_TEAM_PACKAGE_MEMBERS', '导入专家团从源包清单确定成员')
        for ident in member_release_ids:
            release = db.get(ExpertRelease, ident)
            if (not release or release.org_id != agent.org_id or release.agent_id == agent.id
                    or release.revoked_at or release.snapshot['card']['expert_type'] != 'agent'):
                fail(409, 'EXPERT_TEAM_MEMBER_UNAVAILABLE', '请选择同组织未撤回的单专家发布版本')
            member = db.get(Agent, release.agent_id)
            if not member or not member.is_enabled or not member.is_visible or member.deleted_at:
                fail(409, 'EXPERT_TEAM_MEMBER_UNAVAILABLE', '所选团队成员已隐去或停用')
            frozen = release.snapshot['profile']
            role = {key: frozen[key] for key in ('id', 'key', 'name', 'version', 'executor_key', 'executor_version', 'instructions')}
            role['skills'] = [{key: item[key] for key in ('id', 'required_permissions', 'release_id', 'sha256')
                              if key in item} for item in frozen['skills']]
            # 受委派的成员没有工具回合。只携带目录版的纯文本规程，权限和撤回仍由上面的引用校验。
            if folder_source and frozen['skills']:
                methods = [_member_method(db, agent.org_id, item) for item in frozen['skills']]
                if (not release.snapshot.get('_catalog_folder')
                        or sum(len(item['instructions']) for item in methods) > MEMBER_METHOD_LIMIT):
                    fail(422, 'EXPERT_TEAM_METHOD_INVALID', '请核对成员的目录来源和技能正文长度')
                role['folder_methods'] = methods
            role['expert_release'] = summary(release)
            role['package'] = {key: frozen['package'][key] for key in ('id', 'sha256') if key in frozen['package']}
            native_members.append(role)
        if len({item['id'] for item in native_members}) != len(native_members):
            fail(422, 'EXPERT_TEAM_MEMBER_DUPLICATE', '同一专家只能加入一个发布版本')
        profile['team_members'] = native_members
    members = team_members(profile)
    if team_execution == 'parallel' and len(members) < 2:
        fail(422, 'EXPERT_TEAM_PARALLEL_REQUIRES_MEMBERS', '并行模式至少需要两名成员')
    profile['team_execution'] = team_execution
    defaults = DEFAULT_TOOLS - ({'load_skill'} if not skills else set())
    if not agent.package_id and not any(s.get('package_id') or s.get('resource_index') for s in profile['skills']):
        defaults -= {'read_package_resource'}
    keys = set(tool_keys) if tool_keys is not None else defaults
    extra = keys - TOOL_PERMISSIONS.keys()
    if extra:
        from app.services.integration_access import expert_options
        if members or profile['package'].get('expert_type') == 'team' or extra - expert_options(db, agent.org_id).keys():
            fail(422, 'EXPERT_TOOL_UNKNOWN', '外部资料仅供已开放该动作的单个专家使用，请检查发布范围')
    if 'delegate_team' in keys or ('research_rate' in keys and not (
            folder_source and folder_source.get('bundle') == 'research' and agent.key == 'project-analysis'
            and research_guide and research_guide['code'] == 'R07' and agent.package_id)):
        fail(422, 'EXPERT_TOOL_UNKNOWN', '选择的工具不在通用专家执行器的注册表中')
    from app.modules.agents.project_checks import MANAGED_TOOLS
    for name in keys & MANAGED_TOOLS.keys():
        bundle, key, code = MANAGED_TOOLS[name]
        if not (folder_source and folder_source.get('bundle') == bundle and agent.key == key and agent.package_id
                and research_guide and research_guide['code'] == code):
            fail(422, 'EXPERT_TOOL_UNKNOWN', '项目核对工具仅供对应的内置专家发布')
    profile['tool_keys'] = sorted(keys)
    card = {**definitions.public_card(agent),
            'expert_type': 'team' if members or profile['package'].get('expert_type') == 'team' else 'agent',
            'source_kind': 'package' if agent.package_id else 'native', 'runtime_kind': 'task'}
    card['team_execution'] = team_execution
    card['members'] = [{'key': member['key'], 'name': member['name']}
                       for member in members]
    if research_guide:
        # 仅由科研模板服务传入。表单随本次版本冻结，同名手工专家不继承其任务约定。
        card['research_guide'] = research_guide
        profile['research_code'] = research_guide['code']
    data = {'schema_version': 1, 'card': card, 'profile': profile, 'member_release_ids': member_release_ids or []}
    if folder_source is not None:
        data['_zip_folder' if folder_source.get('zip_binding') else '_catalog_folder'] = folder_source
    return jsonable_encoder(data)


def publish(db, agent: Agent, member_id: UUID, expected_version: int, tool_keys: list[str] | None,
            request_id: UUID, expected_digest: str, *, member_release_ids: list[UUID] | None = None,
            team_execution='sequential', folder_source: dict | None = None,
            research_guide: dict | None = None) -> tuple[ExpertRelease, bool]:
    existing = db.scalar(select(ExpertRelease).where(ExpertRelease.org_id == agent.org_id,
        ExpertRelease.agent_id == agent.id, ExpertRelease.request_id == request_id))
    if existing:
        if existing.content_sha256 != expected_digest or existing.definition_revision != expected_version or (
                tool_keys is not None and sorted(set(tool_keys)) != existing.snapshot['profile']['tool_keys']) or (
                [str(value) for value in member_release_ids or []] != existing.snapshot.get('member_release_ids', [])
                or team_execution != existing.snapshot['profile'].get('team_execution', 'sequential')):
            fail(409, 'EXPERT_RELEASE_REQUEST_CONFLICT', '发布请求号已用于其他内容')
        return existing, False
    snapshot = draft(db, agent, expected_version, tool_keys,
                     member_release_ids=member_release_ids, team_execution=team_execution, lock=True,
                     folder_source=folder_source, research_guide=research_guide)
    checksum = digest(snapshot)
    if checksum != expected_digest:
        fail(409, 'EXPERT_RELEASE_PREVIEW_CHANGED', '专家内容或关联能力已变化，请重新预览')
    last = db.scalar(select(func.max(ExpertRelease.release_no)).where(ExpertRelease.org_id == agent.org_id,
        ExpertRelease.agent_id == agent.id))
    row = ExpertRelease(org_id=agent.org_id, agent_id=agent.id, release_no=(last or 0) + 1,
        definition_revision=agent.version, snapshot=snapshot, content_sha256=checksum,
        request_id=request_id, created_by=member_id)
    db.add(row)
    db.flush()
    agent.published_release_id = row.id
    db.flush()
    return row, True


def own(db, agent: Agent, release_id: UUID) -> ExpertRelease:
    release = db.get(ExpertRelease, release_id)
    if not release or release.org_id != agent.org_id or release.agent_id != agent.id:
        fail(404, 'EXPERT_RELEASE_NOT_FOUND', '专家发布版本不存在')
    return release


def activate(agent: Agent, release: ExpertRelease, expected_current: UUID | None) -> None:
    if release.revoked_at:
        fail(409, 'EXPERT_RELEASE_REVOKED', REVOKED)
    if agent.published_release_id != expected_current and agent.published_release_id != release.id:
        fail(409, 'EXPERT_RELEASE_CHANGED', CHANGED)
    agent.published_release_id = release.id


def revoke(release: ExpertRelease, member_id: UUID, reason: str) -> None:
    if release.revoked_at is None:
        release.revoked_by, release.revoked_at, release.revoke_reason = member_id, datetime.now(UTC), reason


def checked_profile(db, agent: Agent, release: ExpertRelease, permissions: set[str]) -> dict:
    value = {**release.snapshot['profile'], 'expert_release': summary(release)}
    definitions.check_snapshot(db, agent.org_id, value, permissions)
    return value


def profile(db, agent: Agent, release: ExpertRelease, permissions: set[str]) -> dict:
    try:
        return checked_profile(db, agent, release, permissions)
    except ModelCallError as error:
        fail(409, error.code, error.message)


def check_live(db, org_id: UUID, agent_id: UUID, pinned: dict) -> None:
    release = db.get(ExpertRelease, UUID(pinned['release_id']))
    if (not release or release.org_id != org_id or release.agent_id != agent_id
            or release.revoked_at or release.content_sha256 != pinned['content_sha256']):
        raise ModelCallError('EXPERT_RELEASE_REVOKED', REVOKED)


def launch(db, ctx, agent: Agent, expected: UUID | None, *, lock=False) -> tuple[ExpertRelease | None, dict]:
    if lock:
        lock_agent(db, ctx.org_id, agent.id, shared=True)
        agent = db.scalar(select(Agent).where(Agent.org_id == ctx.org_id, Agent.id == agent.id)
            .execution_options(populate_existing=True))
    if not agent or not agent.is_visible or not agent.is_enabled or agent.deleted_at:
        fail(409, 'AGENT_UNAVAILABLE', '专家已隐藏、停用或不可用')
    if expected and agent.published_release_id != expected:
        fail(409, 'EXPERT_RELEASE_CHANGED', CHANGED)
    if agent.published_release_id:
        release = own(db, agent, agent.published_release_id)
        return release, profile(db, agent, release, ctx.permissions)
    return None, definitions.snapshot(db, agent, ctx.permissions)
