"""组织目录是待审稿。仅经管理员确认后写入现有定义、不可变发布版本和审计。"""
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from uuid import UUID, uuid4

from sqlalchemy import or_, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.errors import fail
from app.models.catalog import Agent, ExpertRelease, Skill, SkillRelease
from app.modules.catalog_folders import Source, scan
from app.modules.agents import bundled_experts
from app.modules.skills import folder_release
from app.schemas_catalog import AgentIn, AgentPatch, SkillIn, SkillPatch, SkillReleasePublish
from app.services import definition_catalog as definitions
from app.services import capability_packages, expert_releases, skill_releases
from app.services.audit import audit
from app.services.authorization import fresh_actor

CHANGES = {'create', 'update'}


@dataclass
class Current:
    row: Agent | Skill
    release_id: UUID | None
    revision: int | None
    revoked: bool
    origin: dict | None

    @property
    def active(self):
        return self.row.active_release_id if isinstance(self.row, Skill) else self.row.published_release_id

    def conflict(self, source: Source, *, restored=False, replace_revoked=False) -> str:
        if self.row.deleted_at or self.row.is_builtin or not self.origin:
            return '同名标识已由其他来源或归档记录占用，请更换目录标识'
        # 仅接受同类型旧目录向插件包的单向升级。已导入的独立归档不能被同名目录接管。
        prior_plugin = self.origin.get('plugin')
        if self.row.package_id and isinstance(self.row, Skill):
            prior = self.origin.get('skill_package')
            if not prior or not source.skill_package or prior['id'] != str(self.row.package_id):
                return '已发布的独立技能包不能由其他来源或旧目录格式覆盖'
            if prior['name'] != source.skill_package.parsed['skills'][0]['source_name']:
                return '技能包的来源名称已改变，请使用新的目录标识'
        elif self.row.package_id:
            if not source.plugin or not prior_plugin or prior_plugin['id'] != str(self.row.package_id):
                return '专家包来源不一致，请核对当前发布版本'
            meta = source.plugin.parsed['package']
            if prior_plugin['name'] != meta['name'] or prior_plugin['entry'] != meta['agent_name']:
                return '同名目录的插件名或入口角色已改变，请使用新的目录标识'
        upgrading = source.plugin and not self.row.package_id and not prior_plugin
        if self.origin['kind'] != source.kind or (self.origin['path'] != source.path and not upgrading):
            return '已有目录来源不同，不能覆盖或切换专家类型'
        if not replace_revoked and (self.revoked or self.release_id != self.active):
            return '已撤回或切换到其他版本，请先核对发布历史'
        if (self.revision != self.row.version and not restored) or not self.row.is_enabled or not self.row.is_visible:
            return '管理后台已单独修改或停用此定义，目录不能覆盖'
        return ''


def _current(db, org_id, model, keys):
    """以最新发布的服务端标记判断归属，激活旧版时不能悄悄将它覆盖。"""
    release, owner = ((SkillRelease, SkillRelease.skill_id) if model is Skill
                      else (ExpertRelease, ExpertRelease.agent_id))
    latest = (select(owner.label('owner'), release.id, release.definition_revision, release.revoked_at,
                     release.snapshot['_catalog_folder'].label('origin'))
              .where(release.org_id == org_id).distinct(owner)
              .order_by(owner, release.release_no.desc()).subquery())
    stmt = (select(model, latest.c.id, latest.c.definition_revision, latest.c.revoked_at, latest.c.origin)
            .outerjoin(latest, latest.c.owner == model.id)
            .where(model.org_id == org_id, or_(model.key.in_(keys), latest.c.origin.is_not(None)))
            .execution_options(populate_existing=True))
    return {row.key: Current(row, ident, revision, revoked is not None, origin)
            for row, ident, revision, revoked, origin in db.execute(stmt)}


def lock_definitions(db, org_id, skill_keys, agent_keys):
    # 与后台激活和发布保持相同的锁顺序。锁后另发查询以观察等待期间已提交的版本。
    db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))'),
               {'scope': f'catalog-folders:{org_id}'})
    for model, keys in ((Agent, agent_keys), (Skill, skill_keys)):
        if not keys:
            continue
        stmt = select(model.id).where(model.org_id == org_id, model.key.in_(keys)).order_by(model.id)
        if model is Agent:
            for ident in db.scalars(stmt):
                expert_releases.lock_agent(db, org_id, ident)
        db.scalars(stmt.with_for_update()).all()


def _modified_plugins(db, org_id, sources, agents, *, lock):
    """只改公共依赖时会复用旧包，不能把后台单独修改过的私有定义带入新版。"""
    expected = {}
    for source in sources:
        current = agents.get(source.key)
        if (source.plugin and current and current.row.package_id and current.origin
                and current.origin.get('plugin') and current.origin['digest'] == source.digest):
            data = source.plugin.parsed
            expected[current.row.package_id] = {
                Agent: {item['source_name'] for item in data['agents'] if not item['is_entry']},
                Skill: {item['source_name'] for item in data['skills']},
            }
    if not expected:
        return set()
    modified = set()
    for model in (Agent, Skill):
        stmt = (select(model.package_id, model.source_name, model.version, model.is_visible,
                       model.is_enabled, model.deleted_at)
                .where(model.org_id == org_id, model.package_id.in_(expected)).order_by(model.id))
        if model is Agent:
            stmt = stmt.where(Agent.id.not_in([state.row.id for state in agents.values() if state.origin]))
        for row in db.execute(stmt.with_for_update(read=True) if lock else stmt):
            names = expected[row.package_id][model]
            if (row.version != 1 or row.is_visible or not row.is_enabled or row.deleted_at
                    or row.source_name not in names):
                modified.add(row.package_id)
            names.discard(row.source_name)
    return modified | {ident for ident, private in expected.items() if any(private.values())}


def _restored_definition(db, current):
    """停用再启用也会增加修订号。仅在发布时的全部业务字段和关联都已恢复后允许继续同步。"""
    row = current.row
    if not row.is_enabled or not row.is_visible or not row.package_id or row.deleted_at:
        return False
    frozen = expert_releases.own(db, row, current.release_id).snapshot
    profile = frozen['profile']
    card = definitions.public_card(row)
    return (all(value == frozen['card'].get(key) for key, value in card.items() if key not in {'id', 'version'})
            and row.instructions == profile['instructions'] and row.executor_version == profile['executor_version']
            and str(row.package_id) == profile['package'].get('id')
            and row.source_name == profile['package'].get('agent_name')
            and [str(skill.id) for skill in definitions.linked(db, row)] == [s['id'] for s in profile['skills']])


def _classify(source, current, actions, method_lengths, modified_plugins, skill_info, *,
              native_upgrade=False, restored=False, replace_revoked=False):
    if skill_info and skill_info['blockers']:
        return 'conflict', '独立技能包存在无法满足的依赖或调用限制，请查看阻断详情'
    if source.plugin and source.plugin.parsed['blockers']:
        return 'conflict', '插件存在未满足的依赖或成员声明，请修复后再预览'
    if current and not native_upgrade and (reason := current.conflict(
            source, restored=restored, replace_revoked=replace_revoked)):
        return 'conflict', reason
    if source.plugin:
        if current and current.row.package_id in modified_plugins:
            return 'conflict', '包内成员或私有技能已单独修改、移除或停用，请重新核对'
        data = source.plugin.parsed
        sizes = {item['source_name']: len(item['instructions']) for item in data['skills']}
        for role in data['agents']:
            if sum(sizes[name] for name in set(role['preload_skills'])) > expert_releases.MEMBER_METHOD_LIMIT:
                return 'conflict', f"角色 {role['source_name']} 的预载技能正文超过 {expert_releases.MEMBER_METHOD_LIMIT} 字"
    changed = []
    for kind, keys in (('skill', source.skills), ('expert', source.members)):
        for key in keys:
            action = actions.get((kind, key))
            if action not in CHANGES | {'unchanged'}:
                label = '技能' if kind == 'skill' else '成员专家'
                return 'conflict', f'{label} {key} 缺失、类型错误或有冲突'
            if action in CHANGES:
                changed.append(key)
            if kind == 'expert' and method_lengths[key] > expert_releases.MEMBER_METHOD_LIMIT:
                return 'conflict', f'成员 {key} 的技能正文合计超过 {expert_releases.MEMBER_METHOD_LIMIT} 字，请精简后再委派'
    if not current:
        return 'create', '创建并发布首个版本'
    if native_upgrade:
        return 'update', '原生版升级为独立插件，沿用原专家 ID 和任务选项，保留历史会话及公共技能'
    if replace_revoked:
        return 'update', '最近发布已撤回。确认后将修改过的内置包发布为新版本并设为默认，旧版继续撤回'
    if source.skill_package and not current.row.package_id:
        return 'update', '将原公共技能升级为独立技能包，保留技能 ID 和历史版本'
    if source.plugin and not current.row.package_id:
        return 'update', '将旧目录升级为插件包，保留原专家标识与历史发布版本'
    if source.digest != current.origin['digest']:
        return 'update', '目录内容已修改'
    if changed:
        return 'update', '更新所引用的版本（' + '、'.join(changed) + '）'
    return 'unchanged', '与当前版本一致'


def _skill_info(source, plan):
    parsed = source.skill_package.parsed
    meta, skill = parsed['package'], parsed['skills'][0]
    return {'name': skill['source_name'], 'version': meta['version'], 'file_count': meta['file_count'],
            'sha256': source.digest, 'has_icon': parsed['has_avatar'], 'scripts': parsed['script_count'],
            'resources': [row['path'] for row in plan.index],
            'warnings': list(dict.fromkeys(parsed['warnings'] + plan.warnings)),
            'blockers': list(dict.fromkeys(parsed['blockers'] + plan.blockers))}


def _item(source, current, action, reason, skill_info=None):
    item = dict(kind=source.kind, key=source.key, name=source.name, path=source.path,
                description=source.description, instructions=source.instructions,
                previous_instructions=current.row.instructions if current and (current.origin or action == 'update') else None,
                skills=source.skills, members=source.members, execution=source.execution,
                action=action, reason=reason)
    if skill_info:
        item['skill_package'] = skill_info
    if source.plugin:
        parsed = source.plugin.parsed
        meta = parsed['package']
        team = parsed['manifest'].get('teamInfo') or {}
        item['plugin'] = {
            'name': meta['name'], 'version': meta['version'], 'entry': meta['agent_name'],
            'file_count': meta['file_count'], 'sha256': source.digest,
            'skills': [skill['source_name'] for skill in parsed['skills']],
            'members': (team.get('memberAgents') or []) if source.kind == 'team' else [],
            'warnings': parsed['warnings'], 'blockers': parsed['blockers'],
        }
    return item


def _directory(org_id):
    settings = get_settings()
    root = Path(settings.catalog_folders_root)
    if not root.is_absolute():
        fail(503, 'CATALOG_FOLDER_CONFIG', '目录根路径必须是服务器绝对路径')
    directory = str(root / str(org_id))
    if settings.catalog_folders_host_directory:
        host = PureWindowsPath(settings.catalog_folders_host_directory)
        if not host.is_absolute() or host.anchor.startswith('\\\\') or '..' in host.parts:
            fail(503, 'CATALOG_FOLDER_CONFIG', '本机目录显示配置无效')
        if host.name != str(org_id):
            fail(403, 'CATALOG_FOLDER_SCOPE', '此组织没有配置本机目录')
        if not (root / str(org_id)).is_dir():
            fail(503, 'CATALOG_FOLDER_MOUNT', '本组织的只读目录未挂载，请检查部署配置')
        directory = str(host)
    return root, directory


def _plan(db, ctx, *, lock=False, bundle=None):
    for kind in ('agents', 'skills'):
        definitions.require_admin(db, ctx, kind)
    if bundle:
        root = 'bundled-experts/' + bundle
        directory = '内置 WorkBuddy 插件 · ' + bundled_experts.GROUPS[bundle]
        sources = bundled_experts.sources(bundle)
    else:
        root, directory = _directory(ctx.org_id)
        sources = scan(root, ctx.org_id)
    skill_keys = [s.key for s in sources if s.kind == 'skill']
    agent_keys = [s.key for s in sources if s.kind != 'skill']
    if lock:
        lock_definitions(db, ctx.org_id, skill_keys, agent_keys)
    skills = _current(db, ctx.org_id, Skill, skill_keys)
    agents = _current(db, ctx.org_id, Agent, agent_keys)
    modified_plugins = _modified_plugins(db, ctx.org_id, sources, agents, lock=lock)
    delegated = {key for team in sources for key in team.members}
    member_skills = {key for s in sources if s.kind == 'expert' and s.key in delegated for key in s.skills}
    prepared, sizes = {}, {}
    for s in sources:
        if s.kind != 'skill':
            continue
        sizes[s.key] = len(s.instructions)
        if s.skill_package:
            parsed = s.skill_package.parsed
            method = folder_release.plan(s.instructions, parsed['skills'][0]['source_runtime'], parsed['files'])
            prepared[s.key] = method
            if s.key in member_skills and not method.blockers:
                sizes[s.key] = method.member_length(s.instructions, parsed['files'])
    method_lengths = {s.key: sum(sizes.get(key, 0) for key in s.skills)
                      + (sum(len(skill['instructions']) for skill in s.plugin.parsed['skills']) if s.plugin else 0)
                      for s in sources if s.kind == 'expert'}
    items, actions, revisions = [], {}, []
    candidates = set()
    if bundle == 'core' and any(key in agents and not agents[key].row.package_id for key in agent_keys):
        from app.services.research_experts import migration_candidates
        candidates, baseline = migration_candidates(db, ctx, lock=lock)
        revisions.append(['native', baseline])
    for source in sources:
        current = (skills if source.kind == 'skill' else agents).get(source.key)
        skill_info = _skill_info(source, prepared[source.key]) if source.skill_package else None
        native_upgrade = bool(source.key in candidates and current and not current.origin and source.plugin
                              and not current.row.package_id and current.active == current.release_id
                              and not current.revoked and current.revision == current.row.version)
        managed = bool(bundle and current and current.origin and current.origin.get('bundle') == bundle)
        restored = managed and current.revision != current.row.version and _restored_definition(db, current)
        replace_revoked = managed and current.revoked and source.digest != current.origin['digest']
        action, reason = _classify(source, current, actions, method_lengths, modified_plugins, skill_info,
                                   native_upgrade=native_upgrade, restored=restored, replace_revoked=replace_revoked)
        options = bundled_experts.ENTRIES[source.key].options(source) if bundle else None
        if current and current.origin and current.origin.get('bundle') != bundle:
            action, reason = 'conflict', '内置专家包与组织目录的定义不能互相接管'
        elif options and action == 'unchanged' and current.origin.get('options_digest') != expert_releases.digest(options):
            action, reason = 'update', '工具范围或任务表单已修改'
        actions[source.kind, source.key] = action
        items.append(_item(source, current, action, reason, skill_info))
        if options:
            items[-1].update(options)
            revisions.append(['options', source.key, expert_releases.digest(options)])
        revisions.append([source.kind, source.key, source.path, source.digest, action,
                          [str(current.row.id), current.row.version, str(current.active),
                           str(current.release_id), current.revoked] if current else None])
    for existing, present in ((skills, skill_keys), (agents, agent_keys)):
        for key in sorted(existing.keys() - set(present)):
            state = existing[key]
            if state.origin and state.origin.get('bundle') == bundle and not state.row.deleted_at:
                items.append(dict(kind=state.origin['kind'], key=key, name=state.row.name, path=state.origin['path'],
                                  action='missing', reason='文件缺失，保留数据库中的定义和版本',
                                  description=state.row.description, instructions='', previous_instructions=None,
                                  skills=[], members=[], execution='sequential'))
                revisions.append(['missing', state.origin['path'], str(state.active)])
    digest = expert_releases.digest({'directory': directory, 'root': str(root), 'org': str(ctx.org_id),
                                     'revisions': revisions})
    can_publish = 'conflict' not in actions.values() and bool(CHANGES.intersection(actions.values()))
    preview = dict(directory=directory, digest=digest, items=items, can_publish=can_publish)
    return preview, sources, skills, agents


def preview(db, ctx, *, bundle=None):
    return _plan(db, ctx, bundle=bundle)[0]


def _release_skill(db, ctx, source, current, origin):
    fields = dict(name=source.name, description=source.description, instructions=source.instructions)
    if source.skill_package:
        row = capability_packages.store_folder_skill(db, ctx, source, current.row if current else None)
        origin['skill_package'] = {'id': str(row.package_id), 'name': row.source_name}
    elif current:
        body = SkillPatch(expected_version=current.row.version, **fields)
        row = definitions.save(db, ctx, Skill, body, current.row.id)
    else:
        row = definitions.save(db, ctx, Skill, SkillIn(key=source.key, is_enabled=True, uses_releases=True, **fields))
    _, checksum = skill_releases.draft(db, row, row.version, folder_source=origin)
    command = SkillReleasePublish(expected_version=row.version, expected_active_release_id=row.active_release_id,
                                  expected_digest=checksum, client_request_id=uuid4())
    released, _ = skill_releases.publish(db, row, ctx.member.id, command, folder_source=origin)
    return row, released


def _release_agent(db, ctx, source, current, origin, skill_rows, agent_rows):
    fields = dict(name=source.name, description=source.description, instructions=source.instructions,
                  skill_ids=[skill_rows[key].id for key in source.skills])
    if source.plugin and (not current or not current.origin or current.origin['digest'] != source.digest):
        row = capability_packages.store_folder_plugin(
            db, ctx, source, current.row if current else None, [skill_rows[key] for key in source.skills],
            private_permissions=(bundled_experts.ENTRIES[source.key].skill_permissions if origin.get('bundle') else None))
    elif not current:
        body = AgentIn(key=source.key, executor_key='workbuddy', category='目录专家', is_enabled=True, **fields)
        row = definitions.save(db, ctx, Agent, body)
    elif current.origin['digest'] != source.digest:
        body = AgentPatch(expected_version=current.row.version, **fields)
        row = definitions.save(db, ctx, Agent, body, current.row.id)
    else:
        # 仅依赖发生变化，保留定义修订号并生成引用新版依赖的发布快照。
        row = current.row
    options = dict(member_release_ids=[agent_rows[key].published_release_id for key in source.members],
                   team_execution=source.execution, folder_source=origin)
    tools = ['load_skill'] if source.skills else []
    if not source.plugin and any(skill_rows[key].package_id for key in source.skills):
        tools.append('read_package_resource')
    if source.plugin:
        meta = source.plugin.parsed['package']
        origin['plugin'] = {'id': str(row.package_id), 'name': meta['name'], 'entry': meta['agent_name']}
        # 仍使用目录发布的最小权限，插件声明不授予宿主机或外部工具权限。
        if source.plugin.parsed['skills'] and not tools:
            tools.append('load_skill')
        tools.append('read_package_resource')
    if origin.get('bundle'):
        # 仅服务端内置源有此标记，外部同名包不能通过清单或客户端请求取得文件工具。
        preset = bundled_experts.ENTRIES[source.key].options(source)
        origin['options_digest'] = expert_releases.digest(preset)
        if preset.get('category'):
            row.category = preset['category']
            row.description = source.description
        tools = preset['tool_keys']
        options['research_guide'] = preset['research_guide']
    snapshot = expert_releases.draft(db, row, row.version, tools, **options)
    released, _ = expert_releases.publish(db, row, ctx.member.id, row.version, tools, uuid4(),
                                         expert_releases.digest(snapshot), **options)
    return row, released


def publish(db, ctx, request, expected_digest, *, bundle=None):
    ctx = fresh_actor(db, ctx, 'agents:manage', shared=True)
    plan, sources, skills, agents = _plan(db, ctx, lock=True, bundle=bundle)
    if plan['digest'] != expected_digest or any(item['action'] == 'conflict' for item in plan['items']):
        fail(409, 'CATALOG_FOLDER_CHANGED', '目录或数据库版本已改变，或存在冲突，请重新预览')
    skill_rows = {key: state.row for key, state in skills.items()}
    agent_rows = {key: state.row for key, state in agents.items()}
    count = 0
    for source, item in zip(sources, plan['items'][:len(sources)], strict=True):
        if item['action'] not in CHANGES:
            continue
        origin = {'kind': source.kind, 'path': source.path, 'digest': source.digest}
        if bundle:
            origin['bundle'] = bundle
        try:
            if source.kind == 'skill':
                row, release = _release_skill(db, ctx, source, skills.get(source.key), origin)
                skill_rows[source.key] = row
            else:
                row, release = _release_agent(db, ctx, source, agents.get(source.key), origin, skill_rows, agent_rows)
                agent_rows[source.key] = row
        except IntegrityError:
            # 同名定义可能在预览以后由另一个入口插入，由请求事务完整回滚。
            fail(409, 'CATALOG_FOLDER_CONCURRENT_WRITE', '定义写入冲突，请重新预览')
        audit(db, ctx, request, 'catalog.folder.publish', source.kind, row.id,
              {'key': source.key, 'action': item['action'], 'batch': expected_digest,
               'release_id': str(release.id), 'version': row.version, **origin})
        count += 1
    # 批量加锁与发布期间编辑器可能仍在保存。提交前再次比对整批规范化内容。
    if count and (bundled_experts.sources(bundle) if bundle else scan(_directory(ctx.org_id)[0], ctx.org_id)) != sources:
        fail(409, 'CATALOG_FOLDER_CHANGED', '发布期间目录内容发生变化，未写入本次变更，请重新预览')
    return {'published': count}
